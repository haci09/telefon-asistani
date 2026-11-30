# Üniversite Telefon Asistanı: telefonsuz deneme sürümü

> **English summary.** A multilingual voice assistant for universities and other institutions. It answers phone calls (SIP) or microphone input, finds the answer in the institution's own websites in seconds instead of making callers or students search page by page, speaks the reply with Gemini Live (the caller's language is detected by the model), and leaves an e-mail note for staff when it cannot answer. That takes routine questions off reception desks and secretariats; unanswered cases are handed to people. Under the hood: crawler, SQLite FTS5 + Gemini embeddings with Turkish-aware tokenisation, a fallback chain of LLMs (Gemini, Gemma, optional OpenAI/DeepSeek/local), web test page and admin panel, systemd units, 29 automated tests. Tested mainly in Turkish; the knowledge base and prompts are Turkish by default and easy to adapt. MIT licensed.

Arayanın sorusunu dinler, universite.edu.tr sitelerinden (bölümler, öğrenci işleri, akademik takvim PDF'leri) cevap arar ve sesli yanıt verir. Sitede cevap bulamazsa arayanın adını, e-postasını ve sorusunu alır ve Bilgisayar Mühendisliği Bölüm Sekreterliğine e-postayla iletir.

Bu sürüm bilgisayarın mikrofonu ve hoparlörüyle çalışır. Telesis santrali bağlantısı ikinci aşamada eklenecek. Asistanın çekirdeği (`asistan.py`) aynı kalacak, sadece ses girişi ve çıkışı telefon hattına bağlanacak.

## Dosyalar

| Dosya | Görevi |
|---|---|
| `tarayici.py` | universite.edu.tr ve alt alan adlarını tarar, HTML ve PDF metinlerini `veri/dizin.db` içine yazar |
| `dizin.py`, `metin.py` | Türkçe uyumlu arama dizini (SQLite FTS5) |
| `asistan.py` | Gemini Live oturumu, talimatlar ve araçlar (`site_ara`, `not_birak`, `gorusmeyi_bitir`) |
| `notlar.py` | Notu e-postayla gönderir, ayrıca `veri/notlar.csv` dosyasına yazar |
| `sss.yaml` | Sabit bilgileriniz (oda, görüşme saatleri, iletişim...) |
| `mikrofon_deneme.py` | Mikrofonla sesli deneme |
| `yazili_deneme.py` | Gemini'ye bağlanmadan sadece aramayı dener |

## Kurulum (Windows veya Linux)

1. Python 3.11 ya da daha yenisini kurun. Windows'ta kurulum sırasında "Add to PATH" kutusunu işaretleyin.
2. Klasörde bir komut satırı açıp şunları çalıştırın:
   ```
   python -m venv .venv
   .venv\Scripts\activate          (Linux: source .venv/bin/activate)
   pip install -r requirements.txt
   ```
3. `.env.example` dosyasını kopyalayıp adını `.env` yapın. Gemini API anahtarınızı ve e-posta ayarlarını girin.
   - Gmail ile gönderecekseniz normal şifre çalışmaz. Google hesabında 2 adımlı doğrulamayı açıp bir **uygulama şifresi** oluşturun ve `SMTP_SIFRE` alanına onu yazın.
4. `sss.yaml` dosyasındaki köşeli parantezli yerleri kendi bilgilerinizle doldurun.

## Çalıştırma

```
python tarayici.py --max 300               # önce kısa bir deneme taraması (birkaç dakika)
python yazili_deneme.py ders kayıt haftası  # bulunan sonuçları görün
python tarayici.py                          # tam tarama (5000 sayfaya kadar, uzun sürer)
python mikrofon_deneme.py                   # asistanla konuşun
python mikrofon_deneme.py --kulaklik        # kulaklıkla: asistanın sözünü kesebilirsiniz
```

Hoparlörle denerken asistan konuşurken mikrofon susturulur, böylece kendi sesini duyup karışmaz. Kulaklıkla denemek daha gerçekçi olur, çünkü telefondaki gibi sözünü kesebilirsiniz.

`sss.yaml` dosyasını değiştirdikten sonra asistanı yeniden başlatın. Değişiklik bir sonraki görüşmede geçerli olur.

### Tarama: bir kez tam, sonra her gece sadece değişenler

```
python tarayici.py --tam        # bir kez: sitenin tamamı (sayfa sınırı yok, birkaç saat sürebilir)
python tarayici.py              # her gece: sadece yeni / değişen / kaldırılan sayfalar
```

Gece güncellemesi bilinen her sayfaya "son baktığımdan beri değişti mi?" diye sorar (HTTP ETag / Last-Modified). Değişmeyen sayfa indirilmez. Metni aynı kalan sayfaların (örneğin sadece ziyaretçi sayacı değişenlerin) parçalarına ve anlam vektörlerine dokunulmaz. Gemini embedding yalnızca yeni ya da değişen metin için çağrılır. Ubuntu sunucuda bu zamanlama `sunucu/kurulum.sh` ile otomatik kurulur.

## Kontrol edilecekler

- Konuşma dökümleri `veri/konusmalar/` klasörüne yazılır. Asistanın neyi yanlış anladığını buradan görebilirsiniz.
- Bırakılan notlar e-posta gitmese bile `veri/notlar.csv` dosyasında durur.
- Asistanın talimatları `asistan.py` içindeki `TALIMAT` metnindedir. Selamlama cümlesini ve kuralları oradan değiştirebilirsiniz.

## Bilinen sınırlar

- Arama dizini kelime eşleşmesine dayanır. Soru sitedeki ifadeden çok farklı sorulursa model farklı kelimelerle yeniden arar, ama bazen bulamayabilir. Dökümlere bakıp sık sorulan konuları `sss.yaml` dosyasına eklemek en hızlı çözümdür.
- Taranan sayfalar sadece giriş gerektirmeyen, herkese açık sayfalardır (OBS gibi sistemler taranmaz).
- Sesle söylenen e-posta adresleri yanlış anlaşılabilir. Asistan adresi harf harf tekrarlatır, e-postada da bu konuda bir uyarı yer alır.
- Gemini'nin ücretsiz katmanında Google, gönderilen içeriği ürünlerini geliştirmek için kullanabilir. Arayanlara görüşmenin başında otomatik asistan olduğu söylenir. KVKK aydınlatma metni gerekip gerekmediğini kurumunuzla netleştirin.

## Tekrar eden metinler ve anlam dizini

Sitedeki her sayfada tekrarlanan menü, duyuru kutusu ve alt bilgiler dizinde birebir aynı parçalar olarak birikir (Üniversite taramasında yaklaşık %38). Her taramanın sonunda bunlar "şablon" olarak işaretlenir: her farklı metnin yalnız ilk kopyası aramada ve anlam dizininde kalır. Elle çalıştırmak için `python arama.py --temizle`.

Anlam vektörleri (Gemini Embedding) her farklı metin için bir kez hesaplanır, aynı metne sahip parçalara kopyalanır. Önce `ONCELIKLI_ADRESLER` (varsayılan: bilmuh.universite.edu.tr, akademik takvim, öğrenci işleri, yönetmelik, staj...) işlenir. Ücretsiz kota dolarsa kalan metinler sonraki gecelere kalır. Elle: `python arama.py --vektor`.

## Arama sürerken bekleme cümleleri

Gemini ses modeli arama sonucunu beklerken konuşamadığı için, arama uzarsa program asistanın kendi sesiyle önceden kaydedilmiş cümleleri çalar ("Şu anda üniversitenin web sayfasında arama yapıyorum", "Hâlâ arama yapıyorum, lütfen hatta kalın" ...). Cümleler `bekleme_sesleri.py` içinde; ses ya da metin değişince `python bekleme_sesleri.py --yeniden` çalıştırın. Zamanlama `.env` içinde `BEKLEME_ILK_SN`, `BEKLEME_ARALIK_SN`; okuyucunun süresi `OKUYUCU_TOPLAM_SURE_SN` (25), aramanın mutlak sınırı `AZAMI_ARAMA_SN` (40).

## Telesis bağlantısı (telefon.py)

`telefon.py` santrale bir SIP dahilisi olarak kaydolur (UDP, digest kimlik doğrulama), gelen çağrıyı açar, G.711 (PCMA/PCMU) telefon sesini 16 kHz'e çevirip asistana verir, asistanın 24 kHz sesini 8 kHz'e indirip hatta basar. Asistan vedalaşınca çağrıyı kendisi kapatır. Eşzamanlı çağrı sınırı dolarsa "meşgul" döner.

```
python telefon.py --kayit-testi   # santral bilgileri doğru mu?
python telefon.py                 # çalıştır (sunucuda: sudo systemctl enable --now telefon-asistani)
```

Ayarlar `.env` içinde `SIP_*` satırları. Sunucunun 5062/udp (SIP) ve 40000-40400/udp (ses) portları santralden erişilebilir olmalı.

## Akademik arka plan / Academic background

Bu proje, yazarın sohbet botları (chatbot) ve Wizard of Oz yöntemi üzerine yaptığı çalışmaların uygulamalı devamıdır.
This project is the applied continuation of the author's research on chatbots and the Wizard of Oz method.

- Utar, O. (2023). *Wizard of Oz Tekniğiyle Chatbot Tasarımı* (Yüksek Lisans Tezi). Üniversite, Lisansüstü Eğitim Enstitüsü. Danışman: Prof. Dr. Mehmet Göktürk. <https://hdl.handle.net/20.500.14854/4205>
- Utar, O., Göktürk, M. (2022). *Wizard of Oz Yöntemiyle SSS Chatbot Prototipi Oluşturulması*. International Eastern Conference on Human Computer Interaction, 1(1), 1-6, Nahçıvan.
- Utar, O., Göktürk, M. (2021). *Comparison of Chatbots with Wizard of Oz Technique*. International Conference on Engineering, Natural and Applied Science (ICENAS'21), 1(1).
- Yurtay, Y., Utar, O., Çakıcı, A., Erat, S. (2015). *E-Devlet Kullanımında Türkiye ve Norveç Modeli Karşılaştırması: Veri Madenciliği Örneği*. XVII. Akademik Bilişim Konferansı, Eskişehir, s. 1060-1065.

## License

MIT. See `LICENSE`.
