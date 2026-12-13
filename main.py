import os
import io
import re
import wave
import base64
import requests
from flask import Flask, request, send_file, render_template, jsonify
from gtts import gTTS

app = Flask(__name__)

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
STATIC_GREETING_PATH = os.path.join(app.root_path, "static", "yoyo_2026.mp3")
TTS_MODEL = os.environ.get("GEMINI_TTS_MODEL", "gemini-3.8-flash-lite-tts").strip()
TTS_FALLBACK_MODEL = "gemini-2.5-flash-preview-tts"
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


def pcm_to_wav_bytes(pcm_bytes, sample_rate=24000):
    """Wrap raw 16-bit mono PCM bytes from Gemini TTS into a standard WAV container."""
    wav_fp = io.BytesIO()
    with wave.open(wav_fp, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return wav_fp.getvalue()


@app.route("/api/tts", methods=["POST"])
def tts():
    """Generate speech via Gemini Native TTS (or gTTS when voice == 'gtts') with cache."""
    data = request.get_json(silent=True) or {}
    text = (data.get("text") or "").strip()
    voice = (data.get("voice") or "Charon").strip()
    api_key = GEMINI_API_KEY or (data.get("apiKey") or "").strip()

    if not text:
        return "請提供文字", 400

    if len(text) > 2000:
        text = text[:2000]

    cache_key = (text, voice)
    if cache_key in TTS_CACHE:
        audio_bytes, mime, fname = TTS_CACHE[cache_key]
        return send_file(io.BytesIO(audio_bytes), mimetype=mime, download_name=fname)

    # Option: Google Translate TTS (gTTS) - free, zero quota limit
    if voice == "gtts":
        try:
            mp3_fp = io.BytesIO()
            gTTS(text=text, lang="zh-tw").write_to_fp(mp3_fp)
            audio_bytes = mp3_fp.getvalue()
            if len(TTS_CACHE) >= TTS_CACHE_MAX:
                TTS_CACHE.pop(next(iter(TTS_CACHE)))
            TTS_CACHE[cache_key] = (audio_bytes, "audio/mpeg", "tts.mp3")
            return send_file(io.BytesIO(audio_bytes), mimetype="audio/mpeg", download_name="tts.mp3")
        except Exception as e:
            return f"gTTS error: {type(e).__name__}: {e}", 500

    if not api_key:
        return "缺少 Gemini API Key", 400

    def call_tts_model(model_name, include_style=True):
        gen_cfg = {
            "responseModalities": ["AUDIO"],
            "speechConfig": {
                "voiceConfig": {
                    "prebuiltVoiceConfig": {
                        "voiceName": voice
                    }
                }
            },
        }
        if include_style:
            gen_cfg["speechMetadata"] = {
                "style": "Warm, cheerful, gentle Santa Claus grandfather tone in Taiwan Mandarin"
            }
        payload = {
            "contents": [{"parts": [{"text": text}]}],
            "generationConfig": gen_cfg,
        }
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={api_key}"
        return requests.post(url, json=payload, timeout=45)

    print(f"[Google Native TTS] 模型:{TTS_MODEL} | 聲音:{voice} | 長度:{len(text)}")

    try:
        res = call_tts_model(TTS_MODEL, include_style=True)
        if res.status_code in (400, 404):
            print(f"{TTS_MODEL} 回傳 {res.status_code} ({res.text[:150]})，改試 {TTS_FALLBACK_MODEL}")
            res = call_tts_model(TTS_FALLBACK_MODEL, include_style=False)

        if res.status_code != 200:
            err_msg = f"Gemini TTS HTTP {res.status_code}: {res.text[:250]}"
            print(err_msg)
            return err_msg, res.status_code

        body = res.json()
        parts = body.get("candidates", [{}])[0].get("content", {}).get("parts", [])
        inline = next((p.get("inlineData") for p in parts if "inlineData" in p), None)
        if not inline or not inline.get("data"):
            raise RuntimeError(f"No inlineData audio in Gemini TTS response: {str(body)[:200]}")

        raw_bytes = base64.b64decode(inline["data"])
        mime_type = inline.get("mimeType", "audio/L16;rate=24000")

        if "L16" in mime_type or "pcm" in mime_type.lower():
            m = re.search(r"rate=(\d+)", mime_type)
            rate = int(m.group(1)) if m else 24000
            out_bytes = pcm_to_wav_bytes(raw_bytes, sample_rate=rate)
            out_mime = "audio/wav"
            out_name = "tts.wav"
        else:
            out_bytes = raw_bytes
            out_mime = mime_type
            out_name = "tts.wav"

        if len(TTS_CACHE) >= TTS_CACHE_MAX:
            TTS_CACHE.pop(next(iter(TTS_CACHE)))
        TTS_CACHE[cache_key] = (out_bytes, out_mime, out_name)

        return send_file(io.BytesIO(out_bytes), mimetype=out_mime, download_name=out_name)

    except Exception as e:
        err_detail = f"{type(e).__name__}: {e!r}"
        print(f"Gemini TTS 錯誤: {err_detail}")
        return err_detail, 500


@app.route("/")
def index():
    return render_template("index.html")


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)

