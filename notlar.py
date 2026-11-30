"""Arayanın sorusunu Bölüm Sekreterliğine (NOT_ALICI) e-posta ile iletir; her not ayrıca CSV'ye yazılır."""
import csv
import os
import re
import smtplib
import ssl
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path

EPOSTA_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[a-z]{2,}$", re.I)


def eposta_gecerli(adres: str) -> bool:
    return bool(EPOSTA_RE.match(adres.strip()))


def _csv_yaz(kayit: dict):
    yol = Path(os.getenv("NOT_CSV", "veri/notlar.csv"))
    yol.parent.mkdir(parents=True, exist_ok=True)
    yeni = not yol.exists()
    with yol.open("a", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(kayit.keys()))
        if yeni:
            w.writeheader()
        w.writerow(kayit)


def _eposta_gonder(konu: str, metin: str, yanit_adresi: str | None = None,
                   alici: str | None = None, gizli_kopya: str | None = None) -> bool:
    alici = alici or os.getenv("NOT_ALICI")
    host = os.getenv("SMTP_SUNUCU")
    if not (alici and host):
        return False
    msg = EmailMessage()
    msg["Subject"] = konu
    msg["From"] = os.getenv("SMTP_GONDEREN") or os.getenv("SMTP_KULLANICI")
    msg["To"] = alici
    if yanit_adresi:
        msg["Reply-To"] = yanit_adresi
    if gizli_kopya:
        msg["Bcc"] = gizli_kopya
    msg.set_content(metin)
    port = int(os.getenv("SMTP_PORT", "587"))
    try:
        ctx = ssl.create_default_context()
        if port == 465:
            with smtplib.SMTP_SSL(host, port, context=ctx, timeout=20) as s:
                s.login(os.getenv("SMTP_KULLANICI"), os.getenv("SMTP_SIFRE"))
                s.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=20) as s:
                s.starttls(context=ctx)
                s.login(os.getenv("SMTP_KULLANICI"), os.getenv("SMTP_SIFRE"))
                s.send_message(msg)
        return True
    except Exception as e:
        print(f"[not] e-posta gönderilemedi: {e}")
        return False


def dokum_gonder(dokum: str, arayan_no: str = "") -> dict:
    """Asistan not almaya söz verip not aracını çağırmadıysa görüşmenin tamamını iletir."""
    kayit = {
        "tarih": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "ad_soyad": "(otomatik: söz verilen not/e-posta yapılmadı, dökümü okuyun)",
        "eposta": "",
        "arayan_no": arayan_no,
        "soru": dokum[-3000:],
        "eposta_gonderildi": "hayir",
    }
    if _eposta_gonder("[BM Telefon Asistanı] Yapılamayan işlem — görüşme dökümü",
                      "Asistan arayana not alacağını ya da e-posta göndereceğini söyledi ama bunu yapamadı.\n"
                      "Arayanın adı ve e-postası aşağıdaki dökümde geçiyor olabilir; gerekirse kendisine siz dönün.\n\n"
                      f"Arayan numara: {arayan_no or '-'}\n\n{dokum}"):
        kayit["eposta_gonderildi"] = "evet"
    _csv_yaz(kayit)
    return {"durum": "tamam"}


def not_birak(ad_soyad: str, eposta: str, soru: str, arayan_no: str = "") -> dict:
    kayit = {
        "tarih": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "ad_soyad": ad_soyad.strip(),
        "eposta": eposta.strip(),
        "arayan_no": arayan_no,
        "soru": soru.strip(),
        "eposta_gonderildi": "hayir",
    }
    if not eposta_gecerli(kayit["eposta"]):
        return {"durum": "hata",
                "mesaj": "E-posta adresi geçersiz görünüyor; arayandan harf harf tekrar isteyin."}

    if _eposta_gonder(
        f"[BM Telefon Asistanı] Yanıt bekleyen soru: {kayit['ad_soyad']}",
        "Bilgisayar Mühendisliği telefon asistanı bir soruyu yanıtlayamadı ve arayana\n"
        "Bölüm Sekreterliği tarafından e-postayla dönüş yapılacağını bildirdi.\n\n"
        f"Tarih: {kayit['tarih']}\n"
        f"Ad Soyad: {kayit['ad_soyad']}\n"
        f"E-posta: {kayit['eposta']}\n"
        f"Arayan numara: {arayan_no or '-'}\n\n"
        f"Soru / mesaj:\n{kayit['soru']}\n\n"
        "Not: Ad ve e-posta telefonda sesle alındı; yazımı hatalı olabilir.\n"
        "Bu e-postayı yanıtlarsanız doğrudan arayana gider.\n",
        yanit_adresi=kayit["eposta"],
    ):
        kayit["eposta_gonderildi"] = "evet"
    _csv_yaz(kayit)
    return {"durum": "tamam",
            "mesaj": "Soru Bölüm Sekreterliğine iletildi."}


def bilgi_gonder(eposta: str, konu: str, ozet: str, kaynaklar: list[str]) -> dict:
    """Asistanın telefonda verdiği bilgiyi arayanın e-postasına gönderir."""
    eposta = eposta.strip()
    if not eposta_gecerli(eposta):
        return {"durum": "hata",
                "mesaj": "E-posta adresi geçersiz görünüyor; arayandan harf harf tekrar isteyin."}
    kaynak_metni = "\n".join(f"- {u}" for u in kaynaklar) or "- (kaynak bağlantısı yok)"
    govde = (
        "Merhaba,\n\n"
        "Üniversite Bilgisayar Mühendisliği Bölümü telefon asistanıyla yaptığınız "
        "görüşmede istediğiniz bilgi aşağıdadır.\n\n"
        f"{ozet.strip()}\n\n"
        f"Kaynak sayfalar:\n{kaynak_metni}\n\n"
        "Tarihler değişebilir; işlem yapmadan önce lütfen kaynak sayfadan güncel hâlini kontrol edin.\n\n"
        "--\nBu e-posta, yapay zekâ destekli telefon asistanı tarafından otomatik olarak gönderilmiştir.\n"
        "Bu bilgiyi siz istemediyseniz bu e-postayı dikkate almayın.\n"
    )
    gitti = _eposta_gonder(f"Üniversite bilgi: {konu.strip()[:80]}", govde,
                           alici=eposta, gizli_kopya=os.getenv("BILGI_GIZLI_KOPYA") or None)
    _csv_yaz({
        "tarih": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "ad_soyad": "(bilgi e-postası)",
        "eposta": eposta,
        "arayan_no": "",
        "soru": f"{konu} | {ozet[:500]}",
        "eposta_gonderildi": "evet" if gitti else "hayir",
    })
    if not gitti:
        return {"durum": "hata", "mesaj": "E-posta şu an gönderilemedi. Arayana bunu söyle; "
                                          "isterse sorusunu Bölüm Sekreterliğine iletmeyi teklif et."}
    return {"durum": "tamam", "mesaj": "Bilgi e-postası gönderildi."}
