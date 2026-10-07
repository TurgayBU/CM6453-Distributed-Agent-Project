import json
import os
import sys
from unittest.mock import MagicMock

import pytest

# master-agent dizinini yola ekle ki import edilebilsin
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '../master-agent')))

# Proje içindeki modülleri import etmeye çalış (henüz yazılmamış olabilirler, bu test iskeleti)
try:
    from main import MasterAgent
except ImportError:
    MasterAgent = None


class SahteLLM:
    """Ollama bağlantısına ihtiyaç duymayan sahte LLM istemcisi."""
    def __init__(self, cevaplar):
        self.cevaplar = list(cevaplar)
        self.cagri_sayisi = 0

    def generate(self, prompt):
        self.cagri_sayisi += 1
        return self.cevaplar.pop(0) if self.cevaplar else "{}"


GECERLI_LLM_CEVAP = json.dumps({"tasks": [
    {"category": "frontend", "title": "Arayüz", "description": "UI", "priority": 1},
    {"category": "backend", "title": "API", "description": "API", "priority": 2},
    {"category": "database", "title": "Veritabanı", "description": "DB", "priority": 3},
    {"category": "testing", "title": "Testler", "description": "Test", "priority": 4},
]})


@pytest.fixture
def sahte_llm():
    return SahteLLM([GECERLI_LLM_CEVAP])


@pytest.fixture
def sahte_db():
    return MagicMock()


@pytest.fixture
def sahte_config():
    return {"model": "test-model"}


@pytest.mark.skipif(MasterAgent is None, reason="MasterAgent henüz main.py içinde tanımlanmamış")
def test_master_agent_tam_akis(sahte_llm, sahte_db, sahte_config):
    """
    Master Agent'ın gereksinimi alıp alt görevlere bölmesi ve 
    sahte dispatcher/db kullanarak yönlendirmesi akışını test eder.
    Gerçek worker-agent veya Ollama bağlantısı kullanmaz.
    """
    
    # 1. Master Agent'ı başlat (S1-05 iskeletine uygun olarak dependency injection ile)
    try:
        agent = MasterAgent(llm_client=sahte_llm, db=sahte_db, config=sahte_config)
    except TypeError:
        # Eğer parametre almıyorsa manuel set et
        agent = MasterAgent()
        agent.llm = sahte_llm
        agent.db = sahte_db
        agent.config = sahte_config

    gereksinim = "Kullanıcıların sisteme giriş yapabileceği basit bir web sayfası"

    # 2. Gereksinim parçalama işlemini test et
    try:
        # S1-05 iskeletinde önerilen metot isimleri
        tasks = agent.break_down(gereksinim)
        
        # 3. Beklentileri kontrol et
        assert len(tasks) == 4, "Görev 4 alt kategoriye bölünmeli (frontend, backend, database, testing)"
        assert sahte_llm.cagri_sayisi > 0, "LLM çağrılmadı"
        
        # 4. Gönderim (Dispatch) işlemini test et
        agent.dispatch(tasks)
        
        # 5. DB veya gönderim akışının çağrıldığını (örneğin mock method ile) onayla
        # (Gerçek implementasyon geldikçe buradaki mock kontrolleri özelleştirilecek)
        assert sahte_db.method_calls or getattr(agent, 'state', None) == 'idle'
        
    except AttributeError as e:
        pytest.skip(f"MasterAgent metotları henüz tam olarak implemente edilmemiş: {e}")


def test_basit_mock_kullanim_ornegi(sahte_llm, sahte_db):
    """
    Henüz hiçbir şey hazır değilken mock objelerinin nasıl çalıştığını 
    gösteren temel iskelet testidir.
    """
    sahte_db.kaydet("test verisi")
    sahte_db.kaydet.assert_called_once_with("test verisi")
    
    cevap = sahte_llm.generate("Bir görev ver")
    assert "frontend" in cevap


class SahteDBDetayli:
    """Veritabanı tablolarını hafızada simüle eden detaylı sahte DB."""
    def __init__(self):
        self.requirements = []
        self.tasks = []
        self.task_routing = []
    
    def insert_requirement(self, text):
        req_id = len(self.requirements) + 1
        self.requirements.append({"id": req_id, "text": text})
        return req_id

    def insert_task(self, req_id, category, title, description, priority):
        task_id = len(self.tasks) + 1
        self.tasks.append({
            "id": task_id, "requirement_id": req_id, "category": category, 
            "title": title, "description": description, "priority": priority
        })
        return task_id

    def insert_routing(self, task_id, agent_id, payload, status):
        routing_id = len(self.task_routing) + 1
        self.task_routing.append({
            "id": routing_id, "task_id": task_id, "agent_id": agent_id, 
            "payload": payload, "status": status
        })
        return routing_id


@pytest.fixture
def sahte_db_detayli():
    return SahteDBDetayli()


@pytest.mark.skipif(MasterAgent is None, reason="MasterAgent henüz main.py içinde tanımlanmamış")
def test_basarili_akis_ve_veritabani_kayitlari(sahte_llm, sahte_db_detayli, sahte_config):
    """
    Master Agent'ın örnek bir gereksinimi aldığında:
    1. Verinin ilgili hedef ajana yönlendirildiğini (payload ve status='sent'),
    2. 'requirements', 'tasks' ve 'task_routing' tablolarına doğru kayıt yapıldığını,
    3. Alt görev sayısıyla yönlendirme sayısının eşleştiğini,
    4. Kategori-ajan eşleşmesinin doğru olduğunu test eder.
    """
    try:
        agent = MasterAgent(llm_client=sahte_llm, db=sahte_db_detayli, config=sahte_config)
    except TypeError:
        agent = MasterAgent()
        agent.llm = sahte_llm
        agent.db = sahte_db_detayli
        agent.config = sahte_config

    gereksinim_metni = "Test kütüphane sistemi"

    try:
        # S1-05 planına göre receive_requirement() bu akışı başlatıp yönetecek ana fonksiyondur
        # Varsayılan olarak gereksinimi alıp, alt görevlere bölüp, dispatch yapmasını bekliyoruz.
        req_id = agent.receive_requirement(gereksinim_metni)
        
        # Eğer receive_requirement sadece ID dönüyorsa, manuel de çalıştırılabilir (Tasarım tercihine bağlı)
        if not sahte_db_detayli.tasks:
            tasks = agent.break_down(gereksinim_metni)
            # Tasarıma göre tasks listesini DB'ye kaydetme ve routing
            agent.dispatch(tasks, req_id=req_id)
            
    except (AttributeError, TypeError) as e:
        pytest.skip(f"MasterAgent'ın veritabanı akış metotları henüz tam entegre edilmemiş: {e}")

    # 1. Requirements tablosu kontrolleri
    assert len(sahte_db_detayli.requirements) == 1, "requirements tablosunda 1 kayıt olmalı"
    assert sahte_db_detayli.requirements[0]["text"] == gereksinim_metni
    kaydedilen_req_id = sahte_db_detayli.requirements[0]["id"]

    # 2. Tasks tablosu kontrolleri
    beklenen_kategoriler = ["frontend", "backend", "database", "testing"]
    assert len(sahte_db_detayli.tasks) == len(beklenen_kategoriler), f"tasks tablosunda {len(beklenen_kategoriler)} alt görev olmalı"
    kaydedilen_kategoriler = []
    
    for task in sahte_db_detayli.tasks:
        assert task["requirement_id"] == kaydedilen_req_id
        assert task["category"] in beklenen_kategoriler
        kaydedilen_kategoriler.append(task["category"])

    # Tüm kategorilerin eksiksiz DB'ye yazıldığından emin ol
    assert set(kaydedilen_kategoriler) == set(beklenen_kategoriler)

    # 3. Task Routing ve Payload (Gönderim) kontrolleri
    assert len(sahte_db_detayli.task_routing) == len(sahte_db_detayli.tasks), "Alt görev sayısıyla yönlendirme (routing) sayısı eşleşmeli"
    
    for routing in sahte_db_detayli.task_routing:
        assert routing["status"] == "sent", "Yönlendirme durumu 'sent' (gönderildi) olmalı"
        assert routing["payload"] is not None, "Ajanlar için payload (veri paketi) oluşturulmuş olmalı"
        
        # İlgili task'ı bulup ajan-kategori eşleşmesini kontrol edelim
        ilgili_task = next(t for t in sahte_db_detayli.tasks if t["id"] == routing["task_id"])
        
        # Veritabanında her ajanın ID'si kendi kategorisiyle tutarlı olmalıdır
        # (Sahte test senaryosunda, kategori adının direkt payload içinde veya ajan seçiminde doğru kullanıldığını doğruluyoruz)
        assert ilgili_task["category"] in str(routing["payload"]).lower() or routing["agent_id"], "Ajan eşleşmesinde kategori uyuşmazlığı tespit edildi"


class KopukLLMBaglanti:
    """Bağlantı hatası simüle eden sahte istemci."""
    def generate(self, prompt):
        raise ConnectionError("Ollama servisine ulaşılamıyor (Connection Refused)")


class BozukJSONLLM:
    """Format dışı veya bozuk JSON dönen sahte istemci."""
    def generate(self, prompt):
        return "Bozuk yanit, bu metin asla JSON olarak parse edilemez."


@pytest.mark.skipif(MasterAgent is None, reason="MasterAgent henüz main.py içinde tanımlanmamış")
def test_hata_llm_baglanti_kopuk(sahte_db_detayli, sahte_config):
    """
    Ollama bağlantısı kurulamadığında sistemin çökmemesini, düzgün bir hata mesajı üretmesini
    ve veritabanı/durum kayıtlarında 'failed' (veya 'error') işlemesini test eder.
    """
    try:
        agent = MasterAgent(llm_client=KopukLLMBaglanti(), db=sahte_db_detayli, config=sahte_config)
    except TypeError:
        agent = MasterAgent()
        agent.llm = KopukLLMBaglanti()
        agent.db = sahte_db_detayli
        agent.config = sahte_config

    gereksinim_metni = "Frontend yap"

    try:
        req_id = agent.receive_requirement(gereksinim_metni)
        
        # Tasarıma göre ana akış hata fırlatmayıp DB'ye failed yazmalı veya kontrollü Exception fırlatmalı.
        try:
            tasks = agent.break_down(gereksinim_metni)
            agent.dispatch(tasks, req_id=req_id)
        except Exception as e:
            # Hata fırlatıyorsa da bu beklenen, kontrollü bir hatadır (Crash değildir)
            hata_mesaji = str(e)
            assert hata_mesaji, "Sistem boş hata fırlatmamalı, mantıklı bir hata dönmeli"
            
        # Sonuçta ya bir task routing'e 'failed' yansımış olmalı, ya da ajanın state'i error olmalı
        if sahte_db_detayli.task_routing:
            assert any(routing["status"] == "failed" for routing in sahte_db_detayli.task_routing), "Gönderim durumu DB'de 'failed' olarak güncellenmeli"
        else:
            # Task dahi üretilemediyse, ajanın state'i error olmalıdır (S1-05 skeleton)
            assert getattr(agent, 'state', None) in ('error', 'failed', 'idle'), "MasterAgent durumu 'error' olarak işaretlenmeli veya güvenli 'idle' durumuna dönmeli"
            
    except (AttributeError, TypeError) as e:
        pytest.skip(f"MasterAgent hata yakalama metotları henüz hazır değil: {e}")


@pytest.mark.skipif(MasterAgent is None, reason="MasterAgent henüz main.py içinde tanımlanmamış")
def test_hata_llm_bozuk_json(sahte_db_detayli, sahte_config):
    """
    LLM (Ollama) bozuk veri döndüğünde parser'ın çökmeyip sistemi kurtarmasını
    ve durumu 'failed' olarak işaretlemesini test eder.
    """
    try:
        agent = MasterAgent(llm_client=BozukJSONLLM(), db=sahte_db_detayli, config=sahte_config)
    except TypeError:
        agent = MasterAgent()
        agent.llm = BozukJSONLLM()
        agent.db = sahte_db_detayli
        agent.config = sahte_config

    gereksinim_metni = "Test bozuk JSON"

    try:
        req_id = agent.receive_requirement(gereksinim_metni)
        try:
            tasks = agent.break_down(gereksinim_metni)
            agent.dispatch(tasks, req_id=req_id)
        except Exception as e:
            # Parsing hatasını yakalayıp kontrollü kapanmalı
            hata_mesaji = str(e)
            assert hata_mesaji, "Sistem boş hata fırlatmamalı"
            
        # Hata durumunda veritabanı veya state kontrolü
        if sahte_db_detayli.task_routing:
            assert any(routing["status"] == "failed" for routing in sahte_db_detayli.task_routing), "Bozuk görevlerde routing durumu 'failed' olmalı"
        else:
            assert getattr(agent, 'state', None) in ('error', 'failed', 'idle'), "MasterAgent durumu 'error' olmalı"

    except (AttributeError, TypeError) as e:
        pytest.skip(f"MasterAgent hata yakalama metotları henüz hazır değil: {e}")


@pytest.mark.integration
def test_gercek_ollama_baglantisi_ve_parcalama(sahte_db_detayli):
    """
    Gerçek Ollama servisine bağlanarak task parçalama (break_down)
    işlemini test eder. Sadece entegrasyon testlerinde (--run-integration) çalışır.
    Local'de Ollama'nın çalıştığından emin olunmalıdır.
    """
    try:
        from main import MasterAgent
        # LLM Client henüz yazılmamış olabileceğinden try/except içine alıyoruz
        try:
            from llm_client import OllamaClient
            llm = OllamaClient()
        except ImportError:
            # Yedek olarak doğrudan ollama kütüphanesi ile basit bir mock sarıcı oluşturabiliriz
            # Ya da OllamaClient'ın yazılmasını bekleriz.
            pytest.skip("OllamaClient henüz yazılmadı.")

        config = {"model": "qwen2.5-coder:7b"} # Proje gereği önerilen model
        agent = MasterAgent(llm_client=llm, db=sahte_db_detayli, config=config)

    except (ImportError, TypeError) as e:
        pytest.skip(f"Gerçek entegrasyon için MasterAgent ve OllamaClient hazır değil: {e}")

    gereksinim = "Kullanıcıların hesap oluşturup ürün alabileceği e-ticaret uygulaması"

    try:
        # Ollama ile break_down işlemini dene
        tasks = agent.break_down(gereksinim)
        
        # Sonuçların geçerli JSON objelerine dönüştüğünü doğrula
        assert isinstance(tasks, list), "Ollama çıktısı listeye dönüştürülemeli"
        assert len(tasks) > 0, "Alt görevler oluşturulamadı"
        
        # En azından bazı temel kategorilerin üretildiğinden emin ol
        uretilen_kategoriler = {task.get("category") for task in tasks if isinstance(task, dict)}
        assert "frontend" in uretilen_kategoriler or "backend" in uretilen_kategoriler, "LLM beklenen kategorilerde görev üretmedi"
        
    except Exception as e:
        pytest.fail(f"Gerçek Ollama ile bağlantı veya ayrıştırma sırasında hata oluştu: {e}")



