"""Mikrofon olmadan, sadece arama dizinini denemek için:

    python yazili_deneme.py "ders kayıt haftası ne zaman"

Asistanın `site_ara` aracıyla göreceği sonuçların aynısını yazdırır.
Gemini'ye bağlanmaz, API kotası harcamaz.
"""
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

from dizin import Dizin

load_dotenv(Path(__file__).with_name(".env"), override=True)

if len(sys.argv) < 2:
    print(__doc__)
    sys.exit(1)

d = Dizin(os.getenv("DIZIN_DOSYASI", "veri/dizin.db"))
print(d.istatistik())
for i, r in enumerate(d.ara(" ".join(sys.argv[1:])), 1):
    print(f"\n#{i} [{r['tur']}] {r['baslik']}\n{r['url']}\n{'-'*60}\n{r['metin']}")
d.close()
