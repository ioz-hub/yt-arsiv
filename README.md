# YT-Arsiv

YouTube oynatma listelerini (ve kanalları) Windows'ta yerel diske arşivleyen küçük bir araç.
Listedeki videoları `yt-dlp` ile indirir; listeden çıkarılan, gizlenen ya da silinen videoları
tespit edip ayrı izler, böylece arşivinizde hiçbir şey sessizce kaybolmaz.

- Playlist **ve kanal** ekleme (kanalda tüm yüklemeler taranır)
- Yeni videoları indirir; indirilen dosyaların sırasını ve adını düzenli tutar
- Listeden çıkanlar / YouTube'da yayından kalkanlar için ayrı sekmeler (`_ListeDisi`, `_YayındanKalkan`)
- `downloads` altındaki `_` ile başlayan her klasör otomatik bir "koleksiyon" sekmesi olur
- Veritabanıyla bağı olmayan dosyaları `_Bilinmeyen` klasörüne toplar
- `yt-dlp`'yi her taramanın başında kendiliğinden günceller (PyPI'den indirir, özetini doğrular, denemeden geçerse kullanır;
  olmazsa eldeki sürümle devam eder). İndirilen sürüm `bilesenler\` klasöründe durur
- İnmeyen videoları nedeni ve deneme sayısıyla `İnmeyenler` sekmesinde gösterir
- Arşivin ikinci kopyasını başka bir diske alır (`Bakım ve Temizlik` → `Arşivi başka diske yedekle`): yalnız yeni ve değişen
  dosyalar kopyalanır, yedekten hiçbir şey silinmez
- "Aynı Videolar": farklı listelerdeki aynı videoları başlık, süre ve (isteğe bağlı) ses parmak iziyle bulur
- Çok sayıda videonun listeden kaybolduğu durumda kendi başına karar vermez, size sorar
- **Depolama:** birincil depo dolarsa yeni indirmeler ek depoya (başka sürücü/klasör) gider; hiçbir yerde yer yoksa indirme temiz durur
- tkinter arayüzü (`YT-Arsiv-GUI.pyw`) ve komut satırı (`yt-arsiv.py`)

> Bu depo yalnızca uygulamayı içerir. Kişisel playlist listeleri, veritabanı, çerezler ve indirilen
> dosyalar depoya **girmez**; ilk çalıştırmada boş bir veritabanı oluşur.

## Kurulum

### Hazır sürüm (önerilen)

[Releases](../../releases) sayfasından `YT-Arsiv-win64.zip` dosyasını indirin, yazılabilir bir klasöre çıkarın
(Program Files dışında) ve `YT-Arsiv.exe`'yi çalıştırın. Python, yt-dlp, ffmpeg ya da fpcalc kurmanız gerekmez;
hepsi pakette gelir.

- Veritabanı (`videos.db`), `downloads\` klasörü ve isteğe bağlı `cookies.txt` exe'nin yanında durur.
- Exe imzasızdır; Windows SmartScreen uyarırsa "Ek bilgi → Yine de çalıştır" deyin. Bazı antivirüsler
  PyInstaller paketlerine yanlış alarm verebilir.
- Güncelleme: yeni zip'i çıkarırken `videos.db` ve `downloads\` klasörünüze dokunmayın.

### Kaynaktan çalıştırma

- Windows, Python (3.14 ile sınandı)
- `pip install -U yt-dlp yt-dlp-ejs`, ayrıca `ffmpeg` (PATH'te ya da `araclar\` içinde)
- Ses parmak izi için `araclar\fpcalc.exe` (Chromaprint 1.5.1) depoda hazır gelir
  (kaynak ve sürüm: `araclar\KAYNAK.txt`, lisans notu: `THIRD-PARTY.md`)
- Exe derlemek için: `pip install pyinstaller`, sonra `python derle.py --ffmpeg C:\yol\ffmpeg.exe`

## Kullanım

Arayüz:

```
Baslat.bat
```

Arayüz işleve göre düzenlidir:

- **Araç çubuğu:** `+ Playlist / Kanal Ekle` · `Tümünü Tara` / `Seçiliyi Tara` · `Bakım ve Temizlik` · `Ayarlar` · video arama.
  Onay bekleyen toplu silinme varsa ayrıca `Onay bekleyen: N` düğmesi görünür.
- **Sekmeler:** `Playlistler`, `Arama` (arşiv) · `Liste Dışı`, `Yayından Kalkan`, `Aynı Videolar` (temizlik; başlıkta
  kayıt sayısı görünür) · `Geçmiş`. Sütun başlığına tıklayınca tablo o sütuna göre sıralanır.
- **Bakım ve Temizlik menüsü:** silinme onayları, klasör onarımı (kayıp dosyaları yeniden bağlama), elle eklenen klasörlerin
  taranması, kopya temizliği / ses analizi, yayından kalkanların YouTube'da yeniden kontrolü.
- **Ayarlar:** `Depolama` (depolar, boş yer sınırı), `İndirme` (indirmeler arası bekleme, uzun videolarda kalite
  sınırı), `Bilgi` (klasörler, yt-dlp / ffmpeg durumu, çerez dosyası).
- **İndirme ilerlemesi:** alt çubukta o an inen şarkının yüzdesi ve tüm indirmenin genel yüzdesi ayrı çubuklarla görünür
  (`İndiriliyor: 12/1000 bitti - Şarkı adı`).
- **İş sırası:** tarama/indirme sürerken video silme, silinme onayı ve liste ekleme engellenmez; sıraya alınır ve
  bir dosya inerken ya da indirmeler arasında beklerken yapılır (alt çubukta `Sırada: N iş`). Yalnızca playlist silme
  ve depo ekleme/kaldırma işin bitmesini bekletir. Pencere kapatılırken sorulur.
- Günlük ekrandaki panelde ve `logs\gui-YYYYAAGG.log` dosyasında tutulur.
- Kısayollar: `Ctrl+N` ekle, `Ctrl+T` tümünü tara, `Ctrl+F` arama, `Ctrl+,` ayarlar, `F5` yenile, `Esc` iptal.

Komut satırı:

```
python yt-arsiv.py add https://www.youtube.com/playlist?list=...  --name Euro1
python yt-arsiv.py add https://www.youtube.com/@kanal
python yt-arsiv.py list
python yt-arsiv.py sync               # tara + yenileri indir + kayıpları işaretle
python yt-arsiv.py status             # kayıp / sorunlu videolar
python yt-arsiv.py silinme            # onay bekleyen toplu silinmeler (--onayla / --koru)
python yt-arsiv.py tara --kuru        # veritabanıyla bağsız dosyaları listele
python yt-arsiv.py depo               # depoların boş yeri ve kayıt sayısı
python yt-arsiv.py depo --ekle D:/YT-Arsiv-2    # ek depo ekle
python yt-arsiv.py ayar               # indirme ayarları + klasörler + yt-dlp/ffmpeg durumu
python yt-arsiv.py ayar --bekleme 20 40 --uzun-dk 30 --uzun-p 720
python yt-arsiv.py history --limit 50
```

## İndirme ayarları

- **İndirmeler arası bekleme** (varsayılan 30-60 sn): art arda indirmeler arasında bu aralıkta rastgele beklenir.
  Kısaltmak taramayı hızlandırır ama YouTube'un bot engeline takılma riskini artırır.
- **Uzun videolarda kalite sınırı** (varsayılan: 20 dakikadan uzun videolar en fazla 1080p): DJ seti gibi uzun
  videoların diski doldurmaması içindir. `0` / "Sınır yok" en iyi kaliteyi indirir.
- Ayar dosyası (`config.json`) bozulursa uygulama üzerine yazmaz ve uyarır; dosyayı düzeltin ya da silin.

## Depolama (disk dolarsa)

Arayüzde **Ayarlar > Depolama** (komut satırında `depo`) birincil depoyu (`downloads`) ve ek depoları gösterir.

- Bir depoda **en az 2048 MB** boş yer kalmalıdır (ayarlanabilir); altına düşerse yeni indirme o depoya başlamaz.
- Birincil depo dolarsa yeni indirmeler sırayla **ek depolara** gider; kayıt dosyanın tam yolunu tutar.
- Hiçbir depoda yer yoksa indirme **temiz durur**: tek uyarı yazılır, "indirme hatası" kaydı oluşmaz,
  yer açılınca ya da ek depo eklenince bir sonraki tarama kaldığı yerden devam eder.
- Dosyalar bulundukları depoda kalır; `_ListeDisi` arşivi de aynı depoda tutulur. Mevcut dosyalar taşınmaz.
- Ek depolar `config.json` içindeki `ek_depolar` listesinde durur (arayüz/`depo` komutu yazar).
- Sınırlar: sabit bağ (yer kazandıran birleştirme) yalnız aynı sürücüde çalışır; ek depodaki dosyaların
  numarası indirildiği andaki sıraya göre kalır (sonradan yeniden numaralanmaz).

## Yaş sınırlı videolar ve bot kontrolü

YouTube bunlar için oturum ister; çerezsiz kalıcı bir yol yoktur. Program çerezi yalnız YouTube oturum istediğinde kullanır.

- **`Ayarlar > Bilgi > YouTube'a giriş yap`**: ayrı bir Edge/Chrome penceresi açılır; giriş yapıp pencereyi kapatın. Bir kez
  yeterlidir, çerez eskirse program aynı profilden (`tarayici-profil\`) kendisi tazeler. Şifreniz programa girmez.
- Ya da kendi `cookies.txt` dosyanızı uygulama klasörüne koyun.
- `cookies.txt` ve `tarayici-profil\` hesabınızın oturumunu içerir: kimseyle paylaşmayın. Oturumu kaldırmak için ikisini silin.
- YouTube, indirme yapan hesabı geçici ya da kalıcı kısıtlayabilir; yedek bir hesap kullanmanız önerilir.

## Korumalar

- **Yedek:** her gün ilk taramada ve her playlist silmeden önce veritabanı `yedek\` klasörüne kopyalanır (son 10 kopya).
- **Arşiv yerinde değilse** (sürücü çıkarılmış, dosyaların çoğu bulunamıyor) tarama başlamaz; her şeyi yeniden indirmek yerine sorar.
- Bağlantı indirme ortasında koparsa taze adresle, kaldığı yerden en çok 2 kez daha denenir. Hatanın nedeni günlüğe ve `Geçmiş`
  sekmesine yazılır.

## Testler

```
python -m unittest test_kapi
```

## Notlar

- Çekirdek mantık `ytarsiv_cekirdek.py`, yan etkilerin geçtiği kapılar `ytarsiv_core.py` içindedir. `ytarsiv_core_cached.pyc`
  çekirdeğin eski derlenmiş hâlidir; yalnız karşılaştırma için durur, program kullanmaz.
- Tüm yazma/silme işlemleri tek kapılardan geçer; kapıyı atlayan kodu `test_kapi.py` yakalar.
- Silme işlemleri kalıcıdır (dosyalar diskten silinir). Veritabanı yedeklenir ama silinen video dosyaları geri gelmez.
