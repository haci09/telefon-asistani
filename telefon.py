"""Telesis (veya herhangi bir SIP santrali) ile telefon asistanı.

Santrale bir dahili olarak kaydolur, gelen çağrıları açar, telefon sesini (G.711, 8 kHz)
Gemini asistanına verir, asistanın sesini hatta basar. Asistan vedalaşınca çağrıyı kapatır.

    python telefon.py                 # servis olarak çalış (systemd: telefon-asistani)
    python telefon.py --kayit-testi   # sadece santrale kaydolmayı dene ve çık

Ayarlar .env dosyasında: SIP_SUNUCU, SIP_PORT, SIP_DAHILI, SIP_KULLANICI, SIP_SIFRE,
isteğe bağlı SIP_YEREL_PORT (5062), RTP_PORT_BASLANGIC (40000), AZAMI_ESZAMANLI_CAGRI (2),
SIP_KAYIT_SURESI (300). Şimdilik sadece UDP taşıma desteklenir (santrallerin çoğunda varsayılan).
"""
import argparse
import asyncio
import hashlib
import os
import random
import re
import socket
import string
import struct
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from dotenv import load_dotenv

import ses_kodek as sk

load_dotenv(Path(__file__).with_name(".env"), override=True)

KISA_BASLIK = {"i": "call-id", "f": "from", "t": "to", "v": "via", "m": "contact",
               "l": "content-length", "c": "content-type", "k": "supported"}
UA_ADI = "Telefon-Asistani/1.0"


def rastgele(n=10) -> str:
    return "".join(random.choices(string.ascii_lowercase + string.digits, k=n))


def log(*a):
    print(time.strftime("%H:%M:%S"), "[telefon]", *a, flush=True)


# ================================================================ SIP mesajı
@dataclass
class SipMesaj:
    ilk_satir: str
    basliklar: list[tuple[str, str]] = field(default_factory=list)
    govde: bytes = b""

    @property
    def istek_mi(self) -> bool:
        return not self.ilk_satir.startswith("SIP/2.0")

    @property
    def yontem(self) -> str:
        return self.ilk_satir.split(" ", 1)[0] if self.istek_mi else ""

    @property
    def kod(self) -> int:
        return int(self.ilk_satir.split(" ")[1]) if not self.istek_mi else 0

    def al(self, ad: str, varsayilan: str = "") -> str:
        ad = ad.lower()
        for k, v in self.basliklar:
            if k == ad:
                return v
        return varsayilan

    def hepsi(self, ad: str) -> list[str]:
        ad = ad.lower()
        return [v for k, v in self.basliklar if k == ad]

    @classmethod
    def coz(cls, veri: bytes) -> "SipMesaj":
        bas, _, govde = veri.partition(b"\r\n\r\n")
        satirlar = bas.decode("utf-8", "replace").split("\r\n")
        m = cls(satirlar[0].strip())
        for s in satirlar[1:]:
            if not s.strip():
                continue
            if s[0] in " \t" and m.basliklar:             # devam satırı
                k, v = m.basliklar[-1]
                m.basliklar[-1] = (k, v + " " + s.strip())
                continue
            k, _, v = s.partition(":")
            k = k.strip().lower()
            k = KISA_BASLIK.get(k, k)
            # virgülle birleştirilmiş Via / Record-Route başlıklarını ayır
            if k in ("via", "record-route", "route"):
                for parca in re.split(r",(?=(?:[^\"]*\"[^\"]*\")*[^\"]*$)", v):
                    m.basliklar.append((k, parca.strip()))
            else:
                m.basliklar.append((k, v.strip()))
        uz = int(m.al("content-length", "0") or 0)
        m.govde = govde[:uz] if uz else govde
        return m

    def bayt(self) -> bytes:
        govde = self.govde or b""
        satirlar = [self.ilk_satir]
        for k, v in self.basliklar:
            if k == "content-length":
                continue
            satirlar.append(f"{'-'.join(p.capitalize() for p in k.split('-')).replace('Call-Id', 'Call-ID').replace('Cseq', 'CSeq').replace('Www-', 'WWW-')}: {v}")
        satirlar.append(f"Content-Length: {len(govde)}")
        return ("\r\n".join(satirlar) + "\r\n\r\n").encode() + govde


def etiket_al(baslik: str) -> str:
    m = re.search(r";\s*tag=([^;>\s]+)", baslik)
    return m.group(1) if m else ""


def uri_al(baslik: str) -> str:
    m = re.search(r"<([^>]+)>", baslik)
    return m.group(1) if m else baslik.split(";")[0].strip()


def kullanici_al(baslik: str) -> str:
    m = re.search(r"sips?:([^@;>]+)@", baslik)
    if m:
        return m.group(1)
    m = re.search(r'"([^"]+)"', baslik)
    return m.group(1) if m else ""


def ozet_yaniti(yontem: str, uri: str, kullanici: str, sifre: str, baslik: str) -> str:
    """WWW-Authenticate / Proxy-Authenticate için Digest (MD5) Authorization değeri."""
    p = dict(re.findall(r'(\w+)="?([^",]*)"?', baslik))
    realm, nonce = p.get("realm", ""), p.get("nonce", "")
    ha1 = hashlib.md5(f"{kullanici}:{realm}:{sifre}".encode()).hexdigest()
    ha2 = hashlib.md5(f"{yontem}:{uri}".encode()).hexdigest()
    deger = f'Digest username="{kullanici}", realm="{realm}", nonce="{nonce}", uri="{uri}", algorithm=MD5'
    qop = p.get("qop", "")
    if "auth" in [q.strip() for q in qop.split(",")]:
        nc, cnonce = "00000001", rastgele(16)
        yanit = hashlib.md5(f"{ha1}:{nonce}:{nc}:{cnonce}:auth:{ha2}".encode()).hexdigest()
        deger += f', qop=auth, nc={nc}, cnonce="{cnonce}"'
    else:
        yanit = hashlib.md5(f"{ha1}:{nonce}:{ha2}".encode()).hexdigest()
    deger += f', response="{yanit}"'
    if p.get("opaque"):
        deger += f', opaque="{p["opaque"]}"'
    return deger


def sdp_coz(govde: bytes) -> tuple[str, int, list[int]]:
    ip, port, pts = "", 0, []
    for s in govde.decode("utf-8", "replace").splitlines():
        if s.startswith("c=IN IP4 "):
            ip = s.split()[-1]
        elif s.startswith("m=audio "):
            p = s.split()
            port = int(p[1])
            pts = [int(x) for x in p[3:] if x.isdigit()]
    return ip, port, pts


def sdp_olustur(ip: str, port: int, pt: int) -> bytes:
    ad = "PCMA" if pt == 8 else "PCMU"
    oturum = int(time.time())
    return (f"v=0\r\no=- {oturum} {oturum} IN IP4 {ip}\r\ns={UA_ADI}\r\nc=IN IP4 {ip}\r\nt=0 0\r\n"
            f"m=audio {port} RTP/AVP {pt} 101\r\na=rtpmap:{pt} {ad}/8000\r\n"
            f"a=rtpmap:101 telephone-event/8000\r\na=fmtp:101 0-16\r\na=ptime:20\r\na=sendrecv\r\n").encode()


# ================================================================ RTP
class RtpOturumu(asyncio.DatagramProtocol):
    """Bir çağrının sesi: gelen G.711 -> 16 kHz PCM kuyruğu, giden 24 kHz PCM -> G.711 (20 ms paketler)."""

    CERCEVE = 160  # 20 ms @ 8 kHz

    def __init__(self, uzak: tuple[str, int], pt: int):
        self.uzak = uzak
        self.pt = pt
        self.gelen: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=200)
        self.giden = np.zeros(0, dtype=np.int16)
        self.dusurucu = sk.Dusurucu24k8k()
        self.onceki = 0
        self.ssrc = random.getrandbits(32)
        self.seq = random.getrandbits(16)
        self.ts = random.getrandbits(32)
        self.transport = None
        self.kapandi = False
        self.alinan = self.gonderilen = 0
        self._isaret = True
        self._gonderici = None

    def connection_made(self, transport):
        self.transport = transport
        self._gonderici = asyncio.ensure_future(self._gonder_dongusu())

    def datagram_received(self, veri, adres):
        if len(veri) < 12 or self.kapandi:
            return
        cc = veri[0] & 0x0F
        pt = veri[1] & 0x7F
        bas = 12 + 4 * cc
        if veri[0] & 0x10 and len(veri) >= bas + 4:      # uzantı başlığı
            bas += 4 + 4 * struct.unpack("!H", veri[bas + 2:bas + 4])[0]
        if pt not in (0, 8):                               # DTMF (101) vb. yok say
            return
        self.uzak = adres                                  # simetrik RTP: NAT arkasında da çalışsın
        ornek = sk.coz(veri[bas:], pt)
        pcm16, self.onceki = sk.yukselt_8k_16k(ornek, self.onceki)
        self.alinan += 1
        if self.gelen.full():
            try:
                self.gelen.get_nowait()
            except asyncio.QueueEmpty:
                pass
        self.gelen.put_nowait(pcm16.tobytes())

    async def giris(self):
        """Asistana 16 kHz PCM parçaları (async iterator). Çağrı bitince durur."""
        while True:
            parca = await self.gelen.get()
            if parca is None:
                return
            yield parca

    def yaz(self, pcm24: bytes):
        x = np.frombuffer(pcm24, dtype=np.int16)
        self.giden = np.concatenate((self.giden, self.dusurucu.isle(x)))

    def temizle(self):
        self.giden = np.zeros(0, dtype=np.int16)
        self.dusurucu.sifirla()

    async def _gonder_dongusu(self):
        sessizlik = np.zeros(self.CERCEVE, dtype=np.int16)
        sonraki = time.monotonic()
        while not self.kapandi:
            if len(self.giden) >= self.CERCEVE:
                cerceve, self.giden = self.giden[:self.CERCEVE], self.giden[self.CERCEVE:]
                isaret = self._isaret
                self._isaret = False
            else:
                cerceve, isaret = sessizlik, False         # sessizlik de gönder: NAT ve santral zamanlayıcıları için
                self._isaret = True
            bas = struct.pack("!BBHII", 0x80, (0x80 if isaret else 0) | self.pt,
                              self.seq & 0xFFFF, self.ts & 0xFFFFFFFF, self.ssrc)
            try:
                self.transport.sendto(bas + sk.kodla(cerceve, self.pt), self.uzak)
                self.gonderilen += 1
            except Exception:
                pass
            self.seq += 1
            self.ts += self.CERCEVE
            sonraki += 0.02
            await asyncio.sleep(max(0.0, sonraki - time.monotonic()))

    def kapat(self):
        if self.kapandi:
            return
        self.kapandi = True
        try:
            self.gelen.put_nowait(None)
        except asyncio.QueueFull:
            self.gelen.get_nowait()
            self.gelen.put_nowait(None)
        if self._gonderici:
            self._gonderici.cancel()
        if self.transport:
            self.transport.close()


# ================================================================ çağrı (diyalog)
@dataclass
class Cagri:
    call_id: str
    yerel_etiket: str
    uzak_etiket: str
    uzak_uri: str            # From (arayan)
    yerel_uri: str           # To (biz)
    hedef: str               # BYE'nin gideceği Contact URI
    rotalar: list[str]
    adres: tuple[str, int]   # SIP mesajlarının gideceği adres
    davet: SipMesaj
    cseq: int = 1
    rtp: RtpOturumu | None = None
    gorev: asyncio.Task | None = None
    ack_alindi: asyncio.Event = field(default_factory=asyncio.Event)
    bitti: bool = False


# ================================================================ SIP kullanıcı ajanı
class SipAjan(asyncio.DatagramProtocol):
    def __init__(self, ayar: dict, asistan_fabrikasi=None):
        self.a = ayar
        self.asistan_fabrikasi = asistan_fabrikasi
        self.transport = None
        self.yerel_ip = ayar["yerel_ip"]
        self.yerel_port = ayar["yerel_port"]
        self.kayit_callid = uuid.uuid4().hex
        self.kayit_etiket = rastgele()
        self.kayit_cseq = 0
        self.kayitli = asyncio.Event()
        self.kayit_hatasi: str | None = None
        self.bekleyen: dict[tuple[str, int, str], asyncio.Future] = {}
        self.cagrilar: dict[str, Cagri] = {}
        self.rtp_port_sirasi = ayar["rtp_baslangic"]
        self.kapaniyor = False

    # --- taşıma
    def connection_made(self, transport):
        self.transport = transport

    def gonder(self, m: SipMesaj, adres: tuple[str, int]):
        self.transport.sendto(m.bayt(), adres)

    def datagram_received(self, veri, adres):
        if veri in (b"\r\n\r\n", b"\r\n") or not veri.strip():
            return                                          # keep-alive
        try:
            m = SipMesaj.coz(veri)
        except Exception as e:
            log("çözülemeyen SIP mesajı:", e)
            return
        if m.istek_mi:
            asyncio.ensure_future(self._istek(m, adres))
        else:
            cseq = m.al("cseq").split()
            anahtar = (m.al("call-id"), int(cseq[0]) if cseq else 0, cseq[1] if len(cseq) > 1 else "")
            f = self.bekleyen.get(anahtar)
            if f and not f.done() and m.kod >= 200:
                f.set_result(m)

    @property
    def sunucu(self) -> tuple[str, int]:
        return (self.a["sunucu_ip"], self.a["port"])

    def _via(self) -> str:
        return f"SIP/2.0/UDP {self.yerel_ip}:{self.yerel_port};branch=z9hG4bK{rastgele(12)};rport"

    def _contact(self) -> str:
        return f"<sip:{self.a['dahili']}@{self.yerel_ip}:{self.yerel_port};transport=udp>"

    async def _istek_gonder(self, m: SipMesaj, adres, bekle: float = 8.0) -> SipMesaj | None:
        cseq = m.al("cseq").split()
        anahtar = (m.al("call-id"), int(cseq[0]), cseq[1])
        f = asyncio.get_running_loop().create_future()
        self.bekleyen[anahtar] = f
        try:
            aralik = 0.5
            bitis = time.monotonic() + bekle
            while time.monotonic() < bitis:
                self.gonder(m, adres)
                try:
                    return await asyncio.wait_for(asyncio.shield(f), timeout=min(aralik, bitis - time.monotonic()))
                except asyncio.TimeoutError:
                    aralik = min(aralik * 2, 4.0)
            return None
        finally:
            self.bekleyen.pop(anahtar, None)

    # --- kayıt (REGISTER)
    async def kaydol(self, sure: int | None = None) -> bool:
        sure = self.a["kayit_suresi"] if sure is None else sure
        alan = self.a["sunucu"]
        uri = f"sip:{alan}"
        yetki = None
        for _ in range(3):
            self.kayit_cseq += 1
            b = [("via", self._via()), ("max-forwards", "70"),
                 ("from", f"<sip:{self.a['dahili']}@{alan}>;tag={self.kayit_etiket}"),
                 ("to", f"<sip:{self.a['dahili']}@{alan}>"),
                 ("call-id", self.kayit_callid), ("cseq", f"{self.kayit_cseq} REGISTER"),
                 ("contact", self._contact()), ("expires", str(sure)),
                 ("allow", "INVITE, ACK, CANCEL, BYE, OPTIONS"), ("user-agent", UA_ADI)]
            if yetki:
                b.append(yetki)
            y = await self._istek_gonder(SipMesaj(f"REGISTER {uri} SIP/2.0", b), self.sunucu)
            if y is None:
                self.kayit_hatasi = "santralden cevap gelmedi (adres/port/güvenlik duvarı?)"
                return False
            if y.kod in (401, 407):
                ad = "www-authenticate" if y.kod == 401 else "proxy-authenticate"
                if yetki is not None:
                    self.kayit_hatasi = "kullanıcı adı veya SIP şifresi yanlış (401)"
                    return False
                yetki = ("authorization" if y.kod == 401 else "proxy-authorization",
                         ozet_yaniti("REGISTER", uri, self.a["kullanici"], self.a["sifre"], y.al(ad)))
                continue
            if 200 <= y.kod < 300:
                self.kayit_hatasi = None
                if sure:
                    self.kayitli.set()
                return True
            self.kayit_hatasi = f"santral reddetti: {y.ilk_satir}"
            return False
        return False

    async def kayit_dongusu(self):
        while not self.kapaniyor:
            ok = await self.kaydol()
            if ok:
                log(f"santrale kayıtlı: {self.a['dahili']}@{self.a['sunucu']}")
                await asyncio.sleep(max(30, self.a["kayit_suresi"] * 0.8))
            else:
                self.kayitli.clear()
                log("kayıt başarısız:", self.kayit_hatasi, "- 30 sn sonra tekrar")
                await asyncio.sleep(30)

    # --- gelen istekler
    def _yanit(self, istek: SipMesaj, kod: int, metin: str, ek=(), govde: bytes = b"",
               yerel_etiket: str | None = None) -> SipMesaj:
        b = [("via", v) for v in istek.hepsi("via")]
        b.append(("from", istek.al("from")))
        to = istek.al("to")
        if yerel_etiket and "tag=" not in to:
            to += f";tag={yerel_etiket}"
        b += [("to", to), ("call-id", istek.al("call-id")), ("cseq", istek.al("cseq"))]
        b += list(ek)
        b.append(("user-agent", UA_ADI))
        return SipMesaj(f"SIP/2.0 {kod} {metin}", b, govde)

    async def _istek(self, m: SipMesaj, adres):
        y = m.yontem
        cid = m.al("call-id")
        if y == "OPTIONS":
            self.gonder(self._yanit(m, 200, "OK", [("allow", "INVITE, ACK, CANCEL, BYE, OPTIONS"),
                                                   ("accept", "application/sdp")]), adres)
        elif y == "INVITE":
            if cid in self.cagrilar:            # yeniden INVITE (re-INVITE / tekrar gönderim)
                c = self.cagrilar[cid]
                self.gonder(self._yanit(m, 200, "OK", [("contact", self._contact()),
                                                       ("content-type", "application/sdp")],
                                        sdp_olustur(self.yerel_ip, c.rtp.transport.get_extra_info("sockname")[1],
                                                    c.rtp.pt), c.yerel_etiket), adres)
                return
            await self._davet(m, adres)
        elif y == "ACK":
            c = self.cagrilar.get(cid)
            if c:
                c.ack_alindi.set()
        elif y == "BYE":
            self.gonder(self._yanit(m, 200, "OK"), adres)
            c = self.cagrilar.get(cid)
            if c and not c.bitti:
                log(f"arayan kapattı ({c.uzak_uri})")
                self._cagriyi_bitir(c)
        elif y == "CANCEL":
            self.gonder(self._yanit(m, 200, "OK"), adres)
            c = self.cagrilar.get(cid)
            if c and not c.ack_alindi.is_set():
                self.gonder(self._yanit(c.davet, 487, "Request Terminated", yerel_etiket=c.yerel_etiket), c.adres)
                self._cagriyi_bitir(c)
        else:
            self.gonder(self._yanit(m, 405, "Method Not Allowed",
                                    [("allow", "INVITE, ACK, CANCEL, BYE, OPTIONS")]), adres)

    async def _davet(self, m: SipMesaj, adres):
        cid = m.al("call-id")
        etkin = sum(1 for c in self.cagrilar.values() if not c.bitti)
        if etkin >= self.a["azami_cagri"]:
            log("meşgul: eşzamanlı çağrı sınırı dolu")
            self.gonder(self._yanit(m, 486, "Busy Here", yerel_etiket=rastgele()), adres)
            return
        ip, port, pts = sdp_coz(m.govde)
        pt = 8 if 8 in pts else (0 if 0 in pts else None)
        if pt is None or not port:
            self.gonder(self._yanit(m, 488, "Not Acceptable Here", yerel_etiket=rastgele()), adres)
            return
        self.gonder(self._yanit(m, 100, "Trying"), adres)
        loop = asyncio.get_running_loop()
        rtp = None
        for deneme in range(50):
            yerel_rtp = self.rtp_port_sirasi
            self.rtp_port_sirasi = self.a["rtp_baslangic"] + ((self.rtp_port_sirasi - self.a["rtp_baslangic"] + 2) % 200)
            try:
                _, rtp = await loop.create_datagram_endpoint(lambda: RtpOturumu((ip or adres[0], port), pt),
                                                             local_addr=("0.0.0.0", yerel_rtp))
                break
            except OSError:
                continue
        if rtp is None:
            self.gonder(self._yanit(m, 503, "Service Unavailable", yerel_etiket=rastgele()), adres)
            return
        rtp_port = rtp.transport.get_extra_info("sockname")[1]
        c = Cagri(call_id=cid, yerel_etiket=rastgele(), uzak_etiket=etiket_al(m.al("from")),
                  uzak_uri=m.al("from"), yerel_uri=m.al("to"), hedef=uri_al(m.al("contact")) or uri_al(m.al("from")),
                  rotalar=m.hepsi("record-route"), adres=adres, davet=m, rtp=rtp)  # UAS: Record-Route sırası korunur
        self.cagrilar[cid] = c
        arayan = kullanici_al(m.al("from")) or "bilinmiyor"
        log(f"gelen çağrı: {arayan} -> {kullanici_al(m.al('to'))} | kodek={'PCMA' if pt == 8 else 'PCMU'}")
        ok = self._yanit(m, 200, "OK",
                         [("record-route", r) for r in m.hepsi("record-route")] +
                         [("contact", self._contact()), ("content-type", "application/sdp"),
                          ("allow", "INVITE, ACK, CANCEL, BYE, OPTIONS")],
                         sdp_olustur(self.yerel_ip, rtp_port, pt), c.yerel_etiket)
        # 200 OK'yi ACK gelene kadar yeniden gönder (RFC 3261 zamanlayıcıları)
        aralik = 0.5
        for _ in range(7):
            if c.bitti:
                return
            self.gonder(ok, adres)
            try:
                await asyncio.wait_for(c.ack_alindi.wait(), timeout=aralik)
                break
            except asyncio.TimeoutError:
                aralik = min(aralik * 2, 4.0)
        if not c.ack_alindi.is_set():
            log("ACK gelmedi; çağrı yine de sürdürülüyor")
        c.gorev = asyncio.ensure_future(self._konusma(c, arayan))

    async def _konusma(self, c: Cagri, arayan: str):
        try:
            asistan = self.asistan_fabrikasi(arayan)
            await asistan.calistir(ses_girisi=c.rtp.giris(), ses_cikisi=c.rtp.yaz, kesinti=c.rtp.temizle)
            await asyncio.sleep(0.3)
            # asistanın son sözlerinin çalınmasını bekle
            for _ in range(100):
                if len(c.rtp.giden) == 0:
                    break
                await asyncio.sleep(0.1)
        except Exception as e:
            log("asistan hatası:", repr(e))
        finally:
            if not c.bitti:
                await self._kapat(c)

    async def _kapat(self, c: Cagri):
        """Bizim tarafımızdan BYE."""
        c.cseq += 1
        b = [("via", self._via()), ("max-forwards", "70"),
             ("from", f"{c.yerel_uri};tag={c.yerel_etiket}" if "tag=" not in c.yerel_uri else c.yerel_uri),
             ("to", c.uzak_uri), ("call-id", c.call_id), ("cseq", f"{c.cseq} BYE"),
             ("user-agent", UA_ADI)]
        b += [("route", r) for r in c.rotalar]
        bye = SipMesaj(f"BYE {c.hedef} SIP/2.0", b)
        self._cagriyi_bitir(c)
        log(f"çağrı kapatılıyor ({kullanici_al(c.uzak_uri)})")
        await self._istek_gonder(bye, c.adres, bekle=4.0)

    def _cagriyi_bitir(self, c: Cagri):
        c.bitti = True
        if c.rtp:
            log(f"ses: alınan={c.rtp.alinan} gönderilen={c.rtp.gonderilen} paket")
            c.rtp.kapat()
        asyncio.get_running_loop().call_later(30, self.cagrilar.pop, c.call_id, None)

    async def kapan(self):
        self.kapaniyor = True
        for c in list(self.cagrilar.values()):
            if not c.bitti:
                await self._kapat(c)
        if self.kayitli.is_set():
            await self.kaydol(sure=0)          # kaydı sil


# ================================================================ ayarlar ve başlatma
def ayarlari_oku() -> dict:
    sunucu = os.getenv("SIP_SUNUCU", "").strip()
    if not sunucu:
        raise SystemExit(".env içinde SIP_SUNUCU boş.")
    tasima = os.getenv("SIP_TASIMA", "udp").strip().lower()
    if tasima not in ("", "udp"):
        raise SystemExit(f"SIP_TASIMA={tasima} henüz desteklenmiyor; şimdilik 'udp' kullanın.")
    port = int(os.getenv("SIP_PORT", "5060") or 5060)
    sunucu_ip = socket.gethostbyname(sunucu)
    # santrale giden yoldaki yerel IP (Contact ve SDP'de bu adres kullanılır)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((sunucu_ip, port))
        yerel_ip = os.getenv("SIP_YEREL_IP") or s.getsockname()[0]
    finally:
        s.close()
    dahili = os.getenv("SIP_DAHILI", "").strip()
    return {
        "sunucu": sunucu, "sunucu_ip": sunucu_ip, "port": port,
        "dahili": dahili, "kullanici": (os.getenv("SIP_KULLANICI") or dahili).strip(),
        "sifre": os.getenv("SIP_SIFRE", "").strip(),
        "yerel_ip": yerel_ip, "yerel_port": int(os.getenv("SIP_YEREL_PORT", "5062")),
        "rtp_baslangic": int(os.getenv("RTP_PORT_BASLANGIC", "40000")),
        "azami_cagri": int(os.getenv("AZAMI_ESZAMANLI_CAGRI", "2")),
        "kayit_suresi": int(os.getenv("SIP_KAYIT_SURESI", "300")),
    }


def varsayilan_asistan(arayan: str):
    from asistan import Asistan
    return Asistan(arayan_no=arayan)


async def calistir(kayit_testi: bool = False, ayar: dict | None = None, asistan_fabrikasi=varsayilan_asistan):
    ayar = ayar or ayarlari_oku()
    loop = asyncio.get_running_loop()
    _, ajan = await loop.create_datagram_endpoint(lambda: SipAjan(ayar, asistan_fabrikasi),
                                                  local_addr=("0.0.0.0", ayar["yerel_port"]))
    log(f"yerel adres {ayar['yerel_ip']}:{ayar['yerel_port']} -> santral {ayar['sunucu']} "
        f"({ayar['sunucu_ip']}:{ayar['port']}), dahili {ayar['dahili']}")
    if kayit_testi:
        ok = await ajan.kaydol()
        if ok:
            log("KAYIT BAŞARILI. Santral bu dahiliyi tanıdı.")
            await ajan.kaydol(sure=0)
        else:
            log("KAYIT BAŞARISIZ:", ajan.kayit_hatasi)
        ajan.transport.close()
        return ok
    try:   # arama sürerken çalınacak bekleme cümleleri (bir kez üretilir, sonra diskten okunur)
        import bekleme_sesleri
        if not await asyncio.wait_for(bekleme_sesleri.hazirla(), 180):
            log("bekleme sesleri üretilemedi; aramalar sırasında sessiz beklenecek")
    except Exception as e:
        log("bekleme sesleri hazırlanamadı:", repr(e)[:80])
    kayit = asyncio.ensure_future(ajan.kayit_dongusu())
    try:
        await asyncio.Event().wait()           # sonsuza kadar çalış
    finally:
        kayit.cancel()
        await ajan.kapan()
        ajan.transport.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--kayit-testi", action="store_true", help="Sadece santrale kaydolmayı dene")
    a = ap.parse_args()
    try:
        ok = asyncio.run(calistir(kayit_testi=a.kayit_testi))
        if a.kayit_testi:
            raise SystemExit(0 if ok else 1)
    except KeyboardInterrupt:
        log("durduruldu")


if __name__ == "__main__":
    main()
