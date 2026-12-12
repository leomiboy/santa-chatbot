import os
import io
import asyncio
import requests
from flask import Flask, request, send_file, render_template, jsonify
import edge_tts

app = Flask(__name__)

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
STATIC_GREETING_PATH = os.path.join(app.root_path, "static", "yoyo_2026.mp3")
TTS_CACHE = {}
TTS_CACHE_MAX = 20


@app.route("/api/config", methods=["GET"])
def config():
    """Return runtime capability flags so the frontend knows if server key or static greeting MP3 is available."""
    return jsonify({
        "hasServerKey": bool(GEMINI_API_KEY),
        "hasStaticGreeting": os.path.isfile(STATIC_GREETING_PATH),
    })


@app.route("/api/models", methods=["POST"])
def list_models():
    """Proxy Gemini model listing using server env key or client-provided key."""
    data = request.get_json(silent=True) or {}
    api_key = GEMINI_API_KEY or (data.get("apiKey") or "").strip()
    if not api_key:
        return jsonify({"error": "缺少 API Key"}), 400

    try:
        res = requests.get(
            f"https://generativelanguage.googleapis.com/v1beta/models?key={api_key}",
            timeout=15,
        )
        return jsonify(res.json()), res.status_code
    except Exception as e:
        return jsonify({"error": str(e)}), 502


@app.route("/api/chat", methods=["POST"])
def chat():
    """Proxy Gemini generateContent so the API key can stay safely on the server."""
    data = request.get_json(silent=True) or {}
    api_key = GEMINI_API_KEY or (data.get("apiKey") or "").strip()
    model = (data.get("model") or "gemini-2.5-flash").strip()
    payload = data.get("payload")

    if not api_key:
        return jsonify({"error": "缺少 API Key"}), 400
    if not payload:
        return jsonify({"error": "缺少對話內容"}), 400

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    try:
        res = requests.post(url, json=payload, timeout=30)
        return jsonify(res.json()), res.status_code
    except Exception as e:
        return jsonify({"error": str(e)}), 502


@app.route("/api/tts", methods=["GET", "POST"])
def tts():
    """Generate MP3 speech via edge-tts; returns 500 on failure so frontend can trigger browser TTS fallback."""
    if request.method == "POST":
        data = request.get_json(silent=True) or request.form
        text = data.get("text")
        voice = data.get("voice", "zh-TW-YunJheNeural")
        rate = data.get("rate", "-5%")
        pitch = data.get("pitch", "-10Hz")
    else:
        text = request.args.get("text")
        voice = request.args.get("voice", "zh-TW-YunJheNeural")
        rate = request.args.get("rate", "-5%")
        pitch = request.args.get("pitch", "-10Hz")

    if not text:
        return "請提供文字", 400

    if len(text) > 2000:
        text = text[:2000]

    print(f"[生成語音] 角色:{voice} | 長度:{len(text)}")

    cache_key = (text, voice, rate, pitch)
    if cache_key in TTS_CACHE:
        return send_file(io.BytesIO(TTS_CACHE[cache_key]), mimetype="audio/mpeg", download_name="tts.mp3")

    try:
        mp3_fp = io.BytesIO()

        async def generate():
            communicate = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch)
            async for chunk in communicate.stream():
                if chunk["type"] == "audio":
                    mp3_fp.write(chunk["data"])

        asyncio.run(generate())

        if mp3_fp.tell() == 0:
            raise RuntimeError("No audio data received from edge-tts")

        audio_bytes = mp3_fp.getvalue()
        if len(TTS_CACHE) >= TTS_CACHE_MAX:
            TTS_CACHE.pop(next(iter(TTS_CACHE)))
        TTS_CACHE[cache_key] = audio_bytes

        return send_file(io.BytesIO(audio_bytes), mimetype="audio/mpeg", download_name="tts.mp3")

    except Exception as e:
        print(f"TTS 錯誤: {e}")
        return str(e), 500


@app.route("/")
def index():
    return render_template("index.html")


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)
