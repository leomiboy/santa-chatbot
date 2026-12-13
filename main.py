import os
import io
import re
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


def sanitize_tts_text(text):
    """Remove control chars, variation selectors, ZWJ, and XML-unsafe chars that make edge-tts drop (1006)."""
    # Keep standard printable chars, newlines, CJK, ASCII, and common punctuation
    text = re.sub(r"[\u200b-\u200f\u202a-\u202e\ufe00-\ufe0f\ufeff]", "", text)
    text = re.sub(r"[<>`*_~|]", "", text)
    text = re.sub(r"[ \t]+", " ", text)
    return text.strip()


def split_text_chunks(text, max_len=45):
    """Split text into short <=45-char phrases so edge-tts responds in <300ms like testVoice."""
    paragraphs = [p.strip() for p in re.split(r"\n+", text) if p.strip()]
    chunks = []
    for p in paragraphs:
        if len(p) <= max_len:
            chunks.append(p)
            continue
        parts = [s.strip() for s in re.split(r"(?<=[。！？!?，,、；;])", p) if s.strip()]
        buf = ""
        for part in parts:
            if len(buf) + len(part) > max_len and buf:
                chunks.append(buf)
                buf = part
            else:
                buf += part
        if buf:
            chunks.append(buf)
    return chunks or [text]


@app.route("/api/tts", methods=["GET", "POST"])
def tts():
    """Generate MP3 speech via edge-tts (auto-chunked & stitched on backend) with cache."""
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

    text = sanitize_tts_text(text)
    if not text:
        return "無有效可朗讀文字", 400

    if len(text) > 2000:
        text = text[:2000]

    cache_key = (text, voice, rate, pitch)
    if cache_key in TTS_CACHE:
        return send_file(io.BytesIO(TTS_CACHE[cache_key]), mimetype="audio/mpeg", download_name="tts.mp3")

    chunks = split_text_chunks(text, max_len=45)
    print(f"[Edge TTS] 角色:{voice} | 長度:{len(text)} | 分段數:{len(chunks)}")

    current_chunk = ""
    try:
        mp3_fp = io.BytesIO()

        async def synth_chunk(chunk_text):
            last_err = None
            for attempt in range(2):
                buf = io.BytesIO()
                try:
                    async def _stream():
                        # 第一次使用指定語速音調；若失敗重試則改用預設參數避免 SSML 相容性問題
                        if attempt == 0:
                            communicate = edge_tts.Communicate(chunk_text, voice, rate=rate, pitch=pitch)
                        else:
                            communicate = edge_tts.Communicate(chunk_text, voice)
                        async for item in communicate.stream():
                            if item["type"] == "audio":
                                buf.write(item["data"])

                    await asyncio.wait_for(_stream(), timeout=6.0)
                    if buf.tell() > 0:
                        return buf.getvalue()
                    last_err = RuntimeError("Empty audio chunk")
                except Exception as exc:
                    last_err = exc
                    print(f"[Edge TTS] 分段失敗 (attempt={attempt}, text={chunk_text!r}): {type(exc).__name__}: {exc!r}")
                    if attempt == 0:
                        await asyncio.sleep(0.25)
            raise last_err

        async def generate_all():
            nonlocal current_chunk
            for chunk_text in chunks:
                current_chunk = chunk_text
                data_bytes = await synth_chunk(chunk_text)
                mp3_fp.write(data_bytes)

        asyncio.run(generate_all())

        if mp3_fp.tell() == 0:
            raise RuntimeError("No audio data received from edge-tts")

        audio_bytes = mp3_fp.getvalue()
        if len(TTS_CACHE) >= TTS_CACHE_MAX:
            TTS_CACHE.pop(next(iter(TTS_CACHE)))
        TTS_CACHE[cache_key] = audio_bytes

        return send_file(io.BytesIO(audio_bytes), mimetype="audio/mpeg", download_name="tts.mp3")

    except Exception as e:
        err_detail = f"{type(e).__name__}: {e!r} | chunk={current_chunk!r}"
        print(f"Edge TTS 錯誤: {err_detail}")
        return err_detail, 500


@app.route("/")
def index():
    return render_template("index.html")


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)
