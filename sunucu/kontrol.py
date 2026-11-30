"""Sunucudan dış servislere erişimi kontrol eder (e-posta göndermez, kota harcamaz denecek kadar az istek atar)."""
import os
import smtplib
import socket
import sqlite3
import ssl
import sys
from pathlib import Path

from dotenv import load_dotenv

KOK = Path(__file__).resolve().parent.parent
load_dotenv(KOK / ".env", override=True)
sorun = 0


def sonuc(ad, ok, ayrinti=""):
    global sorun
    sorun += 0 if ok else 1
    print(f"  [{'TAMAM' if ok else 'SORUN'}] {ad}{(' - ' + ayrinti) if ayrinti else ''}")


print("Sunucu kontrolü:")
# 1. Gemini
try:
    from google import genai
    c = genai.Client(api_key=os.environ["GEMINI_API_KEY"].strip(), http_options={"api_version": "v1beta"})
    n = sum(1 for _ in c.models.list())
    sonuc("Gemini API", True, f"{n} model görünüyor")
except Exception as e:
    sonuc("Gemini API", False, str(e)[:90])
# 2. Üniversite sitesi
try:
    import httpx
    r = httpx.get("https://www.universite.edu.tr", timeout=15, follow_redirects=True)
    sonuc("universite.edu.tr erişimi", r.status_code == 200, f"HTTP {r.status_code}")
except Exception as e:
    sonuc("universite.edu.tr erişimi", False, str(e)[:90])
# 3. E-posta girişi (göndermeden)
try:
    h, p = os.getenv("SMTP_SUNUCU"), int(os.getenv("SMTP_PORT", "587"))
    s = smtplib.SMTP_SSL(h, p, timeout=15) if p == 465 else smtplib.SMTP(h, p, timeout=15)
    if p != 465:
        s.starttls(context=ssl.create_default_context())
    s.login(os.getenv("SMTP_KULLANICI"), os.getenv("SMTP_SIFRE"))
    s.quit()
    sonuc("E-posta girişi", True, f"{h}:{p}")
except Exception as e:
    sonuc("E-posta girişi", False, str(e)[:90])
# 4. Arama dizini
db = KOK / os.getenv("DIZIN_DOSYASI", "veri/dizin.db")
if db.exists():
    d = sqlite3.connect(db)
    sayfa = d.execute("select count(*) from sayfa").fetchone()[0]
    try:
        vek = d.execute("select count(*) from vektor").fetchone()[0]
    except sqlite3.OperationalError:
        vek = 0
    parca = d.execute("select count(*) from parca").fetchone()[0]
    sonuc("Arama dizini", sayfa > 0, f"{sayfa} sayfa, {parca} parça, {vek} anlam vektörü")
else:
    sonuc("Arama dizini", False, "yok; 'sudo systemctl start telefon-asistani-tarama' ile oluşturun")
# 5. Telesis santrali (SIP bilgileri girildiyse): UDP üzerinden SIP OPTIONS "ping"
sip = os.getenv("SIP_SUNUCU")
if sip:
    try:
        sys.path.insert(0, str(KOK))
        import uuid
        from telefon import SipMesaj
        port = int(os.getenv("SIP_PORT", "5060") or 5060)
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(4)
        s.connect((socket.gethostbyname(sip), port))
        yip, yport = s.getsockname()
        m = SipMesaj(f"OPTIONS sip:{sip} SIP/2.0", [
            ("via", f"SIP/2.0/UDP {yip}:{yport};branch=z9hG4bK{uuid.uuid4().hex[:12]};rport"),
            ("max-forwards", "70"), ("from", f"<sip:kontrol@{yip}>;tag=k1"), ("to", f"<sip:{sip}>"),
            ("call-id", uuid.uuid4().hex), ("cseq", "1 OPTIONS")])
        s.send(m.bayt())
        cevap = SipMesaj.coz(s.recv(4096))
        sonuc("Telesis santrali (SIP)", True, f"{sip}:{port} cevap verdi: {cevap.ilk_satir}")
    except socket.timeout:
        sonuc("Telesis santrali (SIP)", False, f"{sip}: cevap yok (adres/port yanlış ya da güvenlik duvarı)")
    except Exception as e:
        sonuc("Telesis santrali (SIP)", False, f"{sip}: {e}")
    print("  Kayıt denemesi için: sudo -u telasistan .venv/bin/python telefon.py --kayit-testi")
print("Tüm kontroller geçti." if not sorun else f"{sorun} sorun var.")
sys.exit(1 if sorun else 0)
