"""Arama sürerken arayanı bilgilendiren bekleme cümleleri.

Gemini ses modeli bir aracın (site_ara) sonucunu beklerken konuşamaz. Bu yüzden bekleme
cümleleri asistanın kendi sesiyle (GEMINI_SES) bir kez üretilip veri/bekleme_sesleri/ altına
kaydedilir; arama uzadıkça program bunları sırayla çalar.

    python bekleme_sesleri.py          # eksik ses dosyalarını üret (ses değişince de çalıştırın)
    python bekleme_sesleri.py --yeniden  # hepsini yeniden üret
"""
import asyncio
import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).with_name(".env"), override=True)

CUMLELER = [
    # İlki model site_ara'yı çağırır çağırmaz çalınır (modelin kendisi söylediğinde tekrarlıyordu)
    "Benimle birlikte hatta bekleyebilir misiniz, konuyu araştırıp size döneceğim.",
    "Şu anda üniversitenin web sayfasında bu konuyla ilgili arama yapıyorum.",
    "Hâlâ arama yapıyorum, lütfen hatta kalın.",
    "Aramaya devam ediyorum, birazdan size döneceğim.",
]
KLASOR = Path(os.getenv("BEKLEME_SES_KLASORU", "veri/bekleme_sesleri"))


def _dosya(ses: str, i: int) -> Path:
    return KLASOR / f"{ses}_{i}.pcm"


def yukle(ses: str | None = None) -> list[bytes] | None:
    """24 kHz 16-bit mono PCM listesi; dosyalar eksikse None."""
    ses = ses or os.getenv("GEMINI_SES", "Kore")
    dosyalar = [_dosya(ses, i) for i in range(len(CUMLELER))]
    if not all(d.exists() and d.stat().st_size > 4800 for d in dosyalar):
        return None
    return [d.read_bytes() for d in dosyalar]


async def _tek_uret(client, model: str, ses: str, cumle: str) -> bytes:
    from google.genai import types
    cfg = types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        speech_config=types.SpeechConfig(voice_config=types.VoiceConfig(
            prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=ses))))
    veri = bytearray()
    async with client.aio.live.connect(model=model, config=cfg) as s:
        await s.send_realtime_input(
            text=f"Şu cümleyi sakin ve kibar bir telefon tonuyla AYNEN oku, başka hiçbir şey söyleme: {cumle}")
        async for m in s.receive():
            if m.data:
                veri.extend(m.data)
            if m.server_content and m.server_content.turn_complete:
                break
    return bytes(veri)


async def hazirla(ses: str | None = None, yeniden: bool = False) -> bool:
    """Eksik bekleme seslerini üretir. Başarılıysa True; hata asistanı durdurmaz."""
    from google import genai
    ses = ses or os.getenv("GEMINI_SES", "Kore")
    if not yeniden and yukle(ses):
        return True
    KLASOR.mkdir(parents=True, exist_ok=True)
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"].strip(),
                          http_options={"api_version": os.getenv("GEMINI_API_SURUM", "v1beta")})
    model = os.getenv("GEMINI_MODEL", "gemini-3.1-flash-live-preview")
    for i, cumle in enumerate(CUMLELER):
        hedef = _dosya(ses, i)
        if hedef.exists() and not yeniden:
            continue
        for deneme in range(3):
            try:
                pcm = await asyncio.wait_for(_tek_uret(client, model, ses, cumle), 40)
                if len(pcm) > 4800:
                    hedef.write_bytes(pcm)
                    print(f"[bekleme] {ses}: '{cumle[:40]}...' ({len(pcm) / 48000:.1f} sn)")
                    break
            except Exception as e:
                print(f"[bekleme] üretilemedi ({str(e)[:60]}), tekrar deneniyor")
                await asyncio.sleep(3)
    return yukle(ses) is not None


if __name__ == "__main__":
    import sys
    ok = asyncio.run(hazirla(yeniden="--yeniden" in sys.argv))
    print("Bekleme sesleri hazır." if ok else "Bekleme sesleri üretilemedi (asistan yine çalışır, sadece sessiz bekler).")
