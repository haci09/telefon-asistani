import os
import tempfile

# Testler gerçek öğrenme veritabanına (veri/ogrenme.db) yazmasın
os.environ["OGRENME_DB"] = os.path.join(tempfile.mkdtemp(prefix="ogrenme-test-"), "ogrenme.db")
# Bekleme sesleri ve uyarı gecikmesi testlerin zamanlamasını bozmasın
os.environ["BEKLEME_SES_KLASORU"] = tempfile.mkdtemp(prefix="bekleme-test-")
os.environ["UYARI_GECIKME_SN"] = "0.05"
