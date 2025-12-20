import os
import io
import asyncio
from flask import Flask, request, send_file, render_template
import edge_tts

app = Flask(__name__)

# --- TTS API 核心邏輯 (升級版：支援 POST) ---
@app.route('/api/tts', methods=['GET', 'POST'])
def tts():
    # 1. 優先嘗試從 JSON 或 Form (POST) 獲取資料，最後才找 URL (GET)
    if request.method == 'POST':
        data = request.get_json(silent=True) or request.form
        text = data.get('text')
        voice = data.get('voice', 'zh-TW-YunJheNeural')
        rate = data.get('rate', '-5%')
        pitch = data.get('pitch', '-10Hz')
    else:
        text = request.args.get('text')
        voice = request.args.get('voice', 'zh-TW-YunJheNeural')
        rate = request.args.get('rate', '-5%')
        pitch = request.args.get('pitch', '-10Hz')

    if not text: return "請提供文字", 400
    
    # 防止文字過長導致記憶體爆掉，但放寬限制
    if len(text) > 2000: text = text[:2000]

    print(f"[生成語音] 角色:{voice} | 長度:{len(text)}")

    try:
        mp3_fp = io.BytesIO()

        async def generate():
            communicate = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch)
            async for chunk in communicate.stream():
                if chunk["type"] == "audio":
                    mp3_fp.write(chunk["data"])

        asyncio.run(generate())
        
        mp3_fp.seek(0)
        return send_file(mp3_fp, mimetype="audio/mpeg", download_name="tts.mp3")

    except Exception as e:
        print(f"錯誤: {e}")
        return str(e), 500

@app.route('/')
def index():
    return render_template('index.html')

if __name__ == '__main__':
    port = int(os.environ.get("PORT", 10000))
    app.run(host='0.0.0.0', port=port)