"""telefon.py'nin sahte bir santrale karşı uçtan uca testi (ağ: sadece 127.0.0.1)."""
import asyncio
import hashlib
import re
import struct
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ses_kodek as sk
import telefon as T

KULLANICI, SIFRE, REALM, NONCE = "4521", "gizli123", "telesis", "abc123nonce"


class SahteSantral(asyncio.DatagramProtocol):
    """REGISTER'a önce 401, doğru digest ile 200 verir; INVITE gönderip RTP alıp verir."""

    def __init__(self):
        self.gelen: asyncio.Queue = asyncio.Queue()
        self.kayit_tamam = asyncio.Event()
        self.kayit_sil = asyncio.Event()

    def connection_made(self, t):
        self.t = t

    def datagram_received(self, veri, adres):
        m = T.SipMesaj.coz(veri)
        if m.istek_mi and m.yontem == "REGISTER":
            yetki = m.al("authorization")
            if not yetki:
                self._yanit(m, adres, "401 Unauthorized",
                            [("www-authenticate", f'Digest realm="{REALM}", nonce="{NONCE}", qop="auth", algorithm=MD5')])
                return
            p = dict(re.findall(r'(\w+)="?([^",]*)"?', yetki))
            ha1 = hashlib.md5(f"{KULLANICI}:{REALM}:{SIFRE}".encode()).hexdigest()
            ha2 = hashlib.md5(f"REGISTER:{p['uri']}".encode()).hexdigest()
            beklenen = hashlib.md5(f"{ha1}:{NONCE}:{p['nc']}:{p['cnonce']}:auth:{ha2}".encode()).hexdigest()
            if p["response"] == beklenen:
                self._yanit(m, adres, "200 OK", [("contact", m.al("contact")), ("expires", m.al("expires"))])
                (self.kayit_sil if m.al("expires") == "0" else self.kayit_tamam).set()
            else:
                self._yanit(m, adres, "403 Forbidden", [])
            return
        self.gelen.put_nowait((m, adres))
        if m.istek_mi and m.yontem == "BYE":
            self._yanit(m, adres, "200 OK", [])

    def _yanit(self, m, adres, durum, ek):
        b = [("via", v) for v in m.hepsi("via")] + [
            ("from", m.al("from")), ("to", m.al("to") + (";tag=pbx1" if "tag=" not in m.al("to") else "")),
            ("call-id", m.al("call-id")), ("cseq", m.al("cseq"))] + ek
        self.t.sendto(T.SipMesaj(f"SIP/2.0 {durum}", b).bayt(), adres)


class RtpUcu(asyncio.DatagramProtocol):
    def __init__(self):
        self.paketler = []

    def connection_made(self, t):
        self.t = t

    def datagram_received(self, veri, adres):
        self.paketler.append((veri, adres))


class SahteAsistan:
    """Gelen sesi okur, 1 sn 440 Hz ton 'konuşur', sonra görüşmeyi bitirir."""
    son = None

    def __init__(self, arayan):
        self.arayan = arayan
        self.alinan_bayt = 0
        SahteAsistan.son = self

    async def calistir(self, ses_girisi, ses_cikisi, kesinti):
        t = np.arange(24000)
        ses_cikisi((np.sin(2 * np.pi * 440 * t / 24000) * 8000).astype(np.int16).tobytes())
        bitis = asyncio.get_running_loop().time() + 1.0
        async for parca in ses_girisi:
            self.alinan_bayt += len(parca)
            if asyncio.get_running_loop().time() > bitis:
                break


async def senaryo():
    loop = asyncio.get_running_loop()
    _, santral = await loop.create_datagram_endpoint(SahteSantral, local_addr=("127.0.0.1", 0))
    santral_port = santral.t.get_extra_info("sockname")[1]
    ayar = {"sunucu": "127.0.0.1", "sunucu_ip": "127.0.0.1", "port": santral_port, "dahili": KULLANICI,
            "kullanici": KULLANICI, "sifre": SIFRE, "yerel_ip": "127.0.0.1", "yerel_port": 0,
            "rtp_baslangic": 41000, "azami_cagri": 1, "kayit_suresi": 300}

    # 1) kayıt testi
    _, ajan = await loop.create_datagram_endpoint(lambda: T.SipAjan(ayar, SahteAsistan),
                                                  local_addr=("127.0.0.1", 0))
    ajan.yerel_port = ajan.transport.get_extra_info("sockname")[1]
    assert await ajan.kaydol() is True
    assert santral.kayit_tamam.is_set()

    # yanlış şifre
    _, kotu = await loop.create_datagram_endpoint(lambda: T.SipAjan({**ayar, "sifre": "yanlis"}, SahteAsistan),
                                                  local_addr=("127.0.0.1", 0))
    kotu.yerel_port = kotu.transport.get_extra_info("sockname")[1]
    assert await kotu.kaydol() is False and "403" in kotu.kayit_hatasi
    kotu.transport.close()

    # 2) gelen çağrı
    _, rtp_ucu = await loop.create_datagram_endpoint(RtpUcu, local_addr=("127.0.0.1", 0))
    rtp_port = rtp_ucu.t.get_extra_info("sockname")[1]
    sdp = (f"v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=-\r\nc=IN IP4 127.0.0.1\r\nt=0 0\r\n"
           f"m=audio {rtp_port} RTP/AVP 0 8 101\r\na=rtpmap:8 PCMA/8000\r\n").encode()
    davet = T.SipMesaj("INVITE sip:4521@127.0.0.1 SIP/2.0", [
        ("via", f"SIP/2.0/UDP 127.0.0.1:{santral_port};branch=z9hG4bKtest1"),
        ("record-route", f"<sip:127.0.0.1:{santral_port};lr>"),
        ("from", '"Ali Veli" <sip:05321234567@127.0.0.1>;tag=arayan1'),
        ("to", "<sip:4521@127.0.0.1>"), ("call-id", "cagri-1@test"), ("cseq", "1 INVITE"),
        ("contact", f"<sip:05321234567@127.0.0.1:{santral_port}>"), ("content-type", "application/sdp")], sdp)
    santral.t.sendto(davet.bayt(), ("127.0.0.1", ajan.yerel_port))

    ok = None
    while ok is None:
        m, _ = await asyncio.wait_for(santral.gelen.get(), 5)
        if not m.istek_mi and m.kod == 200 and "INVITE" in m.al("cseq"):
            ok = m
    _, bot_rtp_port, pts = T.sdp_coz(ok.govde)
    assert pts[0] == 8, "PCMA seçilmeli"
    assert "tag=" in ok.al("to") and ok.al("record-route")
    ack = T.SipMesaj(f"ACK sip:4521@127.0.0.1:{ajan.yerel_port} SIP/2.0", [
        ("via", f"SIP/2.0/UDP 127.0.0.1:{santral_port};branch=z9hG4bKack1"), ("from", davet.al("from")),
        ("to", ok.al("to")), ("call-id", "cagri-1@test"), ("cseq", "1 ACK")])
    santral.t.sendto(ack.bayt(), ("127.0.0.1", ajan.yerel_port))

    # arayanın sesi: 1,5 sn 300 Hz, 20 ms paketler
    t = np.arange(12000)
    ses = (np.sin(2 * np.pi * 300 * t / 8000) * 6000).astype(np.int16)
    for i in range(75):
        bas = struct.pack("!BBHII", 0x80, 8, i, i * 160, 1234)
        rtp_ucu.t.sendto(bas + sk.kodla(ses[i * 160:(i + 1) * 160], 8), ("127.0.0.1", bot_rtp_port))
        await asyncio.sleep(0.02)

    # asistan bitince botun BYE göndermesi beklenir
    bye = None
    while bye is None:
        m, _ = await asyncio.wait_for(santral.gelen.get(), 8)
        if m.istek_mi and m.yontem == "BYE":
            bye = m
    assert bye.ilk_satir.startswith("BYE sip:05321234567@127.0.0.1"), bye.ilk_satir
    assert bye.al("route").startswith("<sip:127.0.0.1"), "Record-Route rotası BYE'de olmalı"
    assert etiket(bye.al("from")) == etiket(ok.al("to")) and "arayan1" in bye.al("to")

    # botun gönderdiği ses: PCMA, 440 Hz baskın
    gelen = [p for p, _ in rtp_ucu.paketler if p[1] & 0x7F == 8]
    assert len(gelen) >= 40, len(gelen)
    pcm = np.concatenate([sk.coz(p[12:], 8) for p in gelen]).astype(float)
    spektrum = np.abs(np.fft.rfft(pcm[: 8000]))
    tepe = np.argmax(spektrum[10:]) + 10
    assert abs(tepe * 8000 / 8000 - 440) < 15, tepe
    assert SahteAsistan.son.arayan == "05321234567"
    assert SahteAsistan.son.alinan_bayt > 16000 * 2 * 0.8   # ~1 sn 16 kHz PCM ulaştı

    # 3) kaydı sil
    await ajan.kapan()
    await asyncio.wait_for(santral.kayit_sil.wait(), 3)
    ajan.transport.close()
    santral.t.close()
    rtp_ucu.t.close()


def etiket(b):
    return T.etiket_al(b)


def test_uctan_uca_cagri():
    asyncio.run(asyncio.wait_for(senaryo(), 30))


def test_mesaj_cozumleme():
    ham = (b"INVITE sip:a@b SIP/2.0\r\nv: SIP/2.0/UDP 1.2.3.4;branch=z9hG4bKa, SIP/2.0/UDP 5.6.7.8;branch=z9hG4bKb\r\n"
           b"f: <sip:x@y>;tag=1\r\nt: <sip:a@b>\r\ni: abc\r\nCSeq: 1 INVITE\r\nl: 4\r\n\r\nabcdEXTRA")
    m = T.SipMesaj.coz(ham)
    assert m.yontem == "INVITE" and len(m.hepsi("via")) == 2 and m.al("call-id") == "abc" and m.govde == b"abcd"
    assert "Call-ID: abc" in m.bayt().decode() and "CSeq: 1 INVITE" in m.bayt().decode()


def test_mesgul():
    async def s():
        loop = asyncio.get_running_loop()
        _, santral = await loop.create_datagram_endpoint(SahteSantral, local_addr=("127.0.0.1", 0))
        ayar = {"sunucu": "127.0.0.1", "sunucu_ip": "127.0.0.1", "port": 1, "dahili": "1", "kullanici": "1",
                "sifre": "", "yerel_ip": "127.0.0.1", "yerel_port": 0, "rtp_baslangic": 41500,
                "azami_cagri": 0, "kayit_suresi": 300}
        _, ajan = await loop.create_datagram_endpoint(lambda: T.SipAjan(ayar, SahteAsistan), local_addr=("127.0.0.1", 0))
        port = ajan.transport.get_extra_info("sockname")[1]
        sp = santral.t.get_extra_info("sockname")[1]
        inv = T.SipMesaj("INVITE sip:1@127.0.0.1 SIP/2.0", [
            ("via", f"SIP/2.0/UDP 127.0.0.1:{sp};branch=z9hG4bKx"), ("from", "<sip:2@x>;tag=a"), ("to", "<sip:1@x>"),
            ("call-id", "c2"), ("cseq", "1 INVITE")], b"v=0\r\nc=IN IP4 127.0.0.1\r\nm=audio 4000 RTP/AVP 8\r\n")
        santral.t.sendto(inv.bayt(), ("127.0.0.1", port))
        m, _ = await asyncio.wait_for(santral.gelen.get(), 3)
        assert m.kod == 486
        ajan.transport.close()
        santral.t.close()
    asyncio.run(s())
