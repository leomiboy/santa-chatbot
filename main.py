import os
import io
import asyncio
from flask import Flask, request, send_file, render_template
import edge_tts

app = Flask(__name__)

# --- TTS API 核心邏輯 ---
@app.route('/api/tts')
def tts():
    # 接收參數
    text = request.args.get('text')
    voice = request.args.get('voice', 'zh-TW-YunJheNeural') # 預設改為 YunJhe (台灣男聲，適合聖誕老人)
    rate = request.args.get('rate', '-5%')   # 語速稍微放慢
    pitch = request.args.get('pitch', '-10Hz') # 音調稍微降低，更像長輩

    if not text: return "請提供文字", 400
    
    # 簡單防呆
    if len(text) > 500: text = text[:500]

    print(f"[生成語音] 角色:{voice} | 內容:{text[:10]}...")

    try:
        mp3_fp = io.BytesIO()

        async def generate():
            # 使用 communicate 產生音訊
            communicate = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch)
            async for chunk in communicate.stream():
                if chunk["type"] == "audio":
                    mp3_fp.write(chunk["data"])

        asyncio.run(generate())
        
        # 指針歸零，準備回傳
        mp3_fp.seek(0)
        return send_file(mp3_fp, mimetype="audio/mpeg", download_name="tts.mp3")

    except Exception as e:
        print(f"錯誤: {e}")
        return str(e), 500

# --- 服務前端頁面 ---
@app.route('/')
def index():
    # Flask 會去 templates 資料夾找 index.html
    return render_template('index.html')

if __name__ == '__main__':
    port = int(os.environ.get("PORT", 10000))
    app.run(host='0.0.0.0', port=port)