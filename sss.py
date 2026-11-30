"""Bölümün elle girdiği sabit soru-cevaplar (sss.yaml)."""
import os
import re
from pathlib import Path

import yaml


def sss_yukle(yol: str | None = None) -> list[tuple[str, str]]:
    yol = Path(yol or os.getenv("SSS_DOSYASI", "sss.yaml"))
    if not yol.exists():
        return []
    veri = yaml.safe_load(yol.read_text(encoding="utf-8")) or []
    cikti = []
    for madde in veri:
        soru = str(madde.get("soru", "")).strip()
        cevap = str(madde.get("cevap", "")).strip()
        # "[Bina adı]" gibi doldurulmamış örnek cevaplar asistana verilmez (köşeli parantezi sesli okumasın)
        if soru and cevap and not re.search(r"\[[^\]]*\]", cevap):
            cikti.append((soru, cevap))
    return cikti


def sss_metni(yol: str | None = None) -> str:
    """Sistem talimatına eklenecek düz metin."""
    satirlar = [f"- Soru: {s}\n  Cevap: {c}" for s, c in sss_yukle(yol)]
    return "\n".join(satirlar) if satirlar else "(Henüz sabit bilgi girilmedi.)"
