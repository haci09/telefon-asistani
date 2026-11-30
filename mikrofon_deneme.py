"""Telefonsuz deneme: bilgisayarın mikrofonu ve hoparlörüyle asistanla konuşun.

    python mikrofon_deneme.py            # ÖNERİLEN: asistan konuşurken mikrofon susturulur (yankı olmaz)
    python mikrofon_deneme.py --kulaklik # sadece kapalı kulaklıkla: asistanın sözünü kesebilirsiniz.
                                         # Ses hoparlörden geliyorsa asistan kendi sesini duyup kendini keser!

Çıkmak için Ctrl+C ya da "görüşürüz" deyip vedalaşın.
"""
import argparse
import asyncio
import threading
import time

import numpy as np
import sounddevice as sd

from asistan import Asistan

GIRIS_HZ, CIKIS_HZ = 16000, 24000
BLOK = 1600  # 100 ms


class Hoparlor:
    def __init__(self):
        self.tampon = bytearray()
        self.kilit = threading.Lock()
        self.son_ses = 0.0  # son gerçek ses çalındığı an
        self.stream = sd.RawOutputStream(samplerate=CIKIS_HZ, channels=1, dtype="int16",
                                         blocksize=2400, callback=self._cb)

    def _cb(self, outdata, frames, time_info, status):
        n = frames * 2
        with self.kilit:
            parca = bytes(self.tampon[:n])
            del self.tampon[:n]
        outdata[:len(parca)] = parca
        if parca:
            self.son_ses = time.monotonic()
        if len(parca) < n:
            outdata[len(parca):] = b"\x00" * (n - len(parca))

    def yaz(self, veri: bytes):
        with self.kilit:
            self.tampon.extend(veri)

    def temizle(self):
        with self.kilit:
            self.tampon.clear()

    @property
    def konusuyor(self) -> bool:
        # Tampon boşalsa da hoparlörden çıkan son sesin odada sönmesi için 0,6 sn daha say
        with self.kilit:
            dolu = len(self.tampon) > 0
        return dolu or (time.monotonic() - self.son_ses) < 0.6


async def mikrofon(hoparlor: Hoparlor, kulaklik: bool):
    loop = asyncio.get_running_loop()
    kuyruk: asyncio.Queue[bytes] = asyncio.Queue(maxsize=50)
    sessizlik = bytes(BLOK * 2)

    def koy(veri: bytes):  # olay döngüsünde çalışır
        if kuyruk.full():
            kuyruk.get_nowait()  # gecikme birikmesin: en eski parçayı at
        kuyruk.put_nowait(veri)

    def cb(indata, frames, time_info, status):
        veri = bytes(indata)
        if not kulaklik and hoparlor.konusuyor:
            veri = sessizlik  # yankıyı önlemek için
        loop.call_soon_threadsafe(koy, veri)

    with sd.RawInputStream(samplerate=GIRIS_HZ, channels=1, dtype="int16",
                           blocksize=BLOK, callback=cb):
        while True:
            yield await kuyruk.get()


async def main(kulaklik: bool):
    import bekleme_sesleri
    try:
        await asyncio.wait_for(bekleme_sesleri.hazirla(), 180)
    except Exception as e:
        print("bekleme sesleri hazırlanamadı:", repr(e)[:80])
    hoparlor = Hoparlor()
    hoparlor.stream.start()
    print("Konuşabilirsiniz. (Ctrl+C ile çıkış)\n")
    try:
        await Asistan(arayan_no="mikrofon-deneme").calistir(
            ses_girisi=mikrofon(hoparlor, kulaklik),
            ses_cikisi=hoparlor.yaz,
            kesinti=hoparlor.temizle,
        )
    finally:
        await asyncio.sleep(0.5)
        hoparlor.stream.stop()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--kulaklik", action="store_true")
    a = ap.parse_args()
    try:
        asyncio.run(main(a.kulaklik))
    except KeyboardInterrupt:
        print("\nÇıkıldı.")
