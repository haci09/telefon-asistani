#!/usr/bin/env bash
# Üniversite Telefon Asistanı — Ubuntu sunucu kurulumu
# Kullanım (paketin açıldığı klasörde):  sudo bash sunucu/kurulum.sh
set -euo pipefail

HEDEF=/opt/telefon-asistani
KULLANICI=telasistan
KAYNAK="$(cd "$(dirname "$0")/.." && pwd)"

[[ $EUID -eq 0 ]] || { echo "Bu betiği sudo ile çalıştırın."; exit 1; }

echo "==> 1/6 Sistem paketleri"
apt-get update -qq
apt-get install -y -qq python3 python3-venv python3-pip sqlite3 ca-certificates >/dev/null
PYV=$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)' \
  || { echo "Python $PYV çok eski; en az 3.10 gerekli (Ubuntu 22.04 ve üstü)."; exit 1; }
echo "    Python $PYV"

echo "==> 2/6 Servis kullanıcısı ($KULLANICI)"
id "$KULLANICI" &>/dev/null || useradd --system --home "$HEDEF" --shell /usr/sbin/nologin "$KULLANICI"

echo "==> 3/6 Dosyalar -> $HEDEF"
mkdir -p "$HEDEF/veri/konusmalar"
# kod dosyaları (veri ve .env varsa üzerine yazılmaz)
for f in "$KAYNAK"/*.py "$KAYNAK"/requirements*.txt "$KAYNAK"/README.md "$KAYNAK"/.env.example; do
  [[ -e "$f" ]] && cp "$f" "$HEDEF/"
done
[[ -e "$HEDEF/sss.yaml" ]] || cp "$KAYNAK/sss.yaml" "$HEDEF/"
cp -r "$KAYNAK/tests" "$KAYNAK/sunucu" "$HEDEF/"
if [[ -e "$KAYNAK/veri/dizin.db" && ! -e "$HEDEF/veri/dizin.db" ]]; then
  cp "$KAYNAK/veri/dizin.db" "$HEDEF/veri/"; echo "    mevcut arama dizini kopyalandı"
fi
if [[ ! -e "$HEDEF/.env" ]]; then
  if [[ -e "$KAYNAK/.env" ]]; then cp "$KAYNAK/.env" "$HEDEF/.env"
  else cp "$HEDEF/.env.example" "$HEDEF/.env"; echo "    UYARI: .env örnekten oluşturuldu, anahtarları girmeniz gerekiyor"; fi
fi

echo "==> 4/6 Python ortamı"
python3 -m venv "$HEDEF/.venv"
"$HEDEF/.venv/bin/pip" install -q --upgrade pip
"$HEDEF/.venv/bin/pip" install -q -r "$HEDEF/requirements-sunucu.txt" pytest

chown -R "$KULLANICI:$KULLANICI" "$HEDEF"
chmod 600 "$HEDEF/.env"           # anahtar ve şifreleri sadece servis kullanıcısı okuyabilsin
chmod 700 "$HEDEF/veri"           # konuşma dökümleri ve notlar kişisel veri içerir

echo "==> 5/6 Tam tarama (bir kez) + gece güncellemesi (her gece 03:17)"
if [[ -d /run/systemd/system ]]; then
  cp "$HEDEF/sunucu/telefon-asistani-tarama.service" "$HEDEF/sunucu/telefon-asistani-tarama.timer" /etc/systemd/system/
  cp "$HEDEF/sunucu/telefon-asistani.service" "$HEDEF/sunucu/telefon-asistani-tam.service" /etc/systemd/system/
  systemctl daemon-reload
  systemctl enable --now telefon-asistani-tarama.timer
  if [[ ! -e "$HEDEF/veri/.tam_tarama_yapildi" ]]; then
    systemctl start --no-block telefon-asistani-tam
    touch "$HEDEF/veri/.tam_tarama_yapildi"; chown "$KULLANICI:$KULLANICI" "$HEDEF/veri/.tam_tarama_yapildi"
    echo "    tam tarama arka planda başladı (birkaç saat sürebilir): journalctl -u telefon-asistani-tam -f"
  fi
else
  echo "    systemd yok (konteyner?); zamanlayıcı kurulmadı"
fi

# Güvenlik duvarı (ufw) açıksa SIP ve ses portlarını aç
if command -v ufw >/dev/null && ufw status | grep -q "Status: active"; then
  ufw allow 5062/udp comment "telefon-asistani SIP" >/dev/null
  ufw allow 40000:40400/udp comment "telefon-asistani RTP" >/dev/null
  echo "    ufw: 5062/udp ve 40000-40400/udp açıldı"
fi
# telefon.py sonradan eklendiyse servis dosyası güncel olsun
if [[ -d /run/systemd/system ]]; then systemctl daemon-reload; fi

echo "==> 6/6 Kontrol"
cd "$HEDEF"
sudo -u "$KULLANICI" .venv/bin/python -m pytest -q tests 2>&1 | tail -1
sudo -u "$KULLANICI" .venv/bin/python sunucu/kontrol.py || true
echo "    bekleme cümleleri (asistanın sesiyle) hazırlanıyor..."
sudo -u "$KULLANICI" timeout 200 .venv/bin/python bekleme_sesleri.py || true

cat <<SON

Kurulum tamam.
  Ayarlar        : sudo nano $HEDEF/.env
  Sabit bilgiler : sudo nano $HEDEF/sss.yaml
  Arama denemesi : cd $HEDEF && sudo -u $KULLANICI .venv/bin/python arama.py "ders kayıt ne zaman"
  Tam tarama     : journalctl -u telefon-asistani-tam -f        (ilk kurulumda bir kez)
  Gece güncelleme: systemctl list-timers telefon-asistani-tarama.timer
  Güncelleme kaydı: journalctl -u telefon-asistani-tarama -n 50
  SIP kayıt testi: cd $HEDEF && sudo -u $KULLANICI .venv/bin/python telefon.py --kayit-testi
  Telefon servisi: sudo systemctl enable --now telefon-asistani
  Telefon kaydı  : journalctl -u telefon-asistani -f
SON
