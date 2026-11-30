"""Okuyucu modellerin kademeli/paralel çalışması, süre sınırı ve OpenAI uyumlu servisler."""
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import arama

PARCALAR = [{"url": "https://www.universite.edu.tr/takvim", "baslik": "Takvim", "metin": "Ders kaydı 12 Şubat 2027"}]


def yap(monkeypatch, modeller, toplam=3.0, kademe=0.5, **env):
    monkeypatch.setenv("ARAMA_MODELI", ",".join(modeller))
    monkeypatch.setenv("OKUYUCU_TOPLAM_SURE_SN", str(toplam))
    monkeypatch.setenv("OKUYUCU_KADEME_SN", str(kademe))
    for k in ("OPENAI_API_KEY", "DEEPSEEK_API_KEY", "YEREL_LLM_URL"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    return arama.Arastirmaci("yok.db", istemci=NS())


def cevap(m):
    return {"bulundu": True, "cevap": f"{m} cevabı", "kaynaklar": ["https://www.universite.edu.tr/takvim", "https://uydurma.com"]}


def test_anahtarsiz_servisler_atlanir(monkeypatch):
    a = yap(monkeypatch, ["gemini-x", "openai:gpt-mini", "deepseek:deepseek-chat", "yerel:qwen"])
    assert a.okuyucu_modeller == ["gemini-x"]
    a = yap(monkeypatch, ["gemini-x", "openai:gpt-mini", "deepseek:deepseek-chat"],
            OPENAI_API_KEY="k", DEEPSEEK_API_KEY="k")
    assert a.okuyucu_modeller == ["gemini-x", "openai:gpt-mini", "deepseek:deepseek-chat"]


def test_yavas_model_varken_siradaki_paralel_baslar(monkeypatch):
    a = yap(monkeypatch, ["yavas", "hizli"], toplam=3, kademe=0.3)

    def tek(m, istem):
        if m == "yavas":
            time.sleep(2.5)
        return {**cevap(m), "okuyucu": m}
    monkeypatch.setattr(a, "_tek_okuyucu", tek)
    t = time.monotonic()
    r = a.oku("soru", PARCALAR)
    assert r["okuyucu"] == "hizli" and time.monotonic() - t < 1.0
    assert r["kaynaklar"] == ["https://www.universite.edu.tr/takvim"]


def test_hata_verende_hemen_siradakine_gecer(monkeypatch):
    a = yap(monkeypatch, ["bozuk", "iyi"], toplam=3, kademe=2)

    def tek(m, istem):
        if m == "bozuk":
            raise RuntimeError("503 UNAVAILABLE")
        return {**cevap(m), "okuyucu": m}
    monkeypatch.setattr(a, "_tek_okuyucu", tek)
    t = time.monotonic()
    assert a.oku("soru", PARCALAR)["okuyucu"] == "iyi" and time.monotonic() - t < 0.5


def test_toplam_sure_asilinca_beklemeden_vazgecer(monkeypatch):
    a = yap(monkeypatch, ["a", "b"], toplam=1.0, kademe=0.3)
    monkeypatch.setattr(a, "_tek_okuyucu", lambda m, i: time.sleep(5))
    t = time.monotonic()
    with pytest.raises(TimeoutError):
        a.oku("soru", PARCALAR)
    assert time.monotonic() - t < 1.5


def test_hepsi_hata_verirse_son_hata(monkeypatch):
    a = yap(monkeypatch, ["a", "b"])
    def tek(m, i):
        raise RuntimeError(f"{m} 429")
    monkeypatch.setattr(a, "_tek_okuyucu", tek)
    with pytest.raises(RuntimeError, match="b 429"):
        a.oku("soru", PARCALAR)


def test_openai_uyumlu_istek_bicimi(monkeypatch):
    a = yap(monkeypatch, ["deepseek:deepseek-chat", "yerel:qwen"], DEEPSEEK_API_KEY="dsk", YEREL_LLM_URL="http://127.0.0.1:11434/v1/")
    gonderilen = []

    def sahte_post(url, json=None, headers=None, timeout=None):
        gonderilen.append((url, json, headers))
        icerik = '```json\n{"bulundu": true, "cevap": "12 Şubat 2027", "kaynaklar": ["https://www.universite.edu.tr/takvim"]}\n```'
        return NS(raise_for_status=lambda: None,
                  json=lambda: {"choices": [{"message": {"content": icerik}}]})
    import httpx
    monkeypatch.setattr(httpx, "post", sahte_post)
    r = a._tek_okuyucu("deepseek:deepseek-chat", "istem")
    assert r["cevap"] == "12 Şubat 2027" and r["okuyucu"] == "deepseek:deepseek-chat"
    url, govde, bas = gonderilen[0]
    assert url == "https://api.deepseek.com/chat/completions"
    assert govde["model"] == "deepseek-chat" and govde["response_format"] == {"type": "json_object"}
    assert bas["Authorization"] == "Bearer dsk"
    a._tek_okuyucu("yerel:qwen", "istem")
    assert gonderilen[1][0] == "http://127.0.0.1:11434/v1/chat/completions"
    assert "Authorization" not in gonderilen[1][2]
