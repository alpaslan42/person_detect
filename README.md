# person_detect — Raspberry Pi ile düşük güç tüketimli insan algılama

USB web kamerasından **YOLO11n** (ONNX Runtime) ile insan algılayan, enerji tüketimini düşük tutmak için
modeli yalnızca gerektiğinde çalıştıran bir sistem. Algılamalar fotoğraf olarak kaydedilir ve bir web
panelinde (Pi'ye bağlı ekranda tam ekran veya ağdaki bir tarayıcıda) canlı gösterilir.

Raspberry Pi 4 (4 GB) ve eski bir Logitech USB web kamerası ile geliştirilip test edildi.

## Nasıl çalışır

```
USB kamera (320×240, 10 fps)
   → hareket kapısı (80×60 gri fark alma, ~1 ms/kare)
   → YOLO gerekli mi?  hareket VAR | kişi takipte | 5 s geçti
        hayır → kareyi atla (enerji tasarrufu)
        evet  → YOLO11n, 320 px, yalnızca "insan" sınıfı (~124 ms, Pi 4)
   → olay: kişi geldi → fotoğraf kaydet (+ isteğe bağlı Telegram) / kişi gitti → günlüğe yaz
   → web paneli :8080  (canlı görüntü + fotoğraf galerisi)
```

Boşta, sahnede hareket yokken YOLO karelerin yalnızca %4–6'sında çalışır; işlemci kullanımı ≈%2.

| Model | 4 çekirdek | 2 çekirdek |
|---|---|---|
| `models/yolo11n.onnx` (320 px, varsayılan) | 124 ms | 178 ms |
| `models/yolo11n_256.onnx` (256 px, daha hızlı) | 84 ms | 110 ms |

## Kurulum (Raspberry Pi OS, 64 bit)

```bash
git clone https://github.com/alpaslan42/person_detect.git ~/persondet
cd ~/persondet
python3 -m venv venv
venv/bin/pip install onnxruntime opencv-python-headless numpy
sudo apt install v4l-utils            # kamera ayarları için (genelde kurulu gelir)

# Deneme
venv/bin/python person_detect.py --http 8080
# Tarayıcıda: http://<pi-ip>:8080
```

### Açılışta otomatik başlatma (sudo gerekmez)

```bash
mkdir -p ~/.config/systemd/user ~/.config/autostart
cp persondet.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now persondet

# Pi'ye bağlı ekranda paneli tam ekran açmak için (masaüstü + otomatik giriş gerekir)
chmod +x kiosk.sh
cp persondet-kiosk.desktop ~/.config/autostart/
```

Çıktılar `~/persondet/service.log` dosyasına yazılır. Tam ekran paneli kapatmak için Alt+F4.

## Önemli parametreler

| Parametre | Varsayılan | Açıklama |
|---|---|---|
| `--http` | 0 (kapalı) | Panel portu |
| `--fps` | 10 | Kamera kare hızı |
| `--conf` | 0.45 | Algılama güven eşiği |
| `--idle-check` | 5 | Hareket yokken bile YOLO kontrol aralığı (s) |
| `--track-fps` | 2 | Kişi varken saniyede en fazla YOLO |
| `--model` | `models/yolo11n.onnx` | 256 px için `models/yolo11n_256.onnx` |
| `--keep-events` | 500 | Saklanacak en fazla fotoğraf |
| `--bench N` | – | N kare ile hız testi |

Tüm liste: `venv/bin/python person_detect.py --help`

## Telegram bildirimi (isteğe bağlı)

`env.example` dosyasını `.env` olarak kopyalayıp `TELEGRAM_BOT_TOKEN` ve `TELEGRAM_CHAT_ID` değerlerini
doldurun. Sohbet kimliğini bulmak için `--telegram-chatid`, denemek için `--telegram-test` kullanılır.
Kişi ilk göründüğünde kutu çizilmiş fotoğraf gönderilir (en az 60 s arayla).

## Bilinen kamera sorunları (Logitech 046d:0824)

- 5 fps ayarında hiç kare göndermiyor → varsayılan 10 fps.
- Şebeke frekansı 60 Hz'e ayarlıysa (Türkiye'de 50 Hz) ışık titremesi hareket sanılıyor → program
  açılışta `power_line_frequency` değerini 50 Hz yapıyor ve dinamik kare hızını kapatıyor.

## Dosyalar

| Dosya | Görevi |
|---|---|
| `person_detect.py` | Ana program |
| `dashboard.html` | Web paneli |
| `models/*.onnx` | YOLO11n modelleri (320 ve 256 px) |
| `persondet.service` | systemd kullanıcı servisi |
| `kiosk.sh`, `persondet-kiosk.desktop` | Paneli Pi ekranında tam ekran açma |
| `bench_infer.py` | Kamerasız hız testi |
| `cam_test.sh`, `net_check.sh`, `disp_check.sh` | Tanılama betikleri |
| `nav_ui/server.py`, `nav_ui/static/index.html` | Pixhawk A → B görev arayüzü (:8090) |
| `nav_ui/navui.service` | Arayüz için systemd kullanıcı servisi |
| `pi_setup/enable_uart.sh`, `pi_setup/add_hotspot.sh` | Pi UART ve arazi hotspot kurulumu |

## Pixhawk A → B görev arayüzü (`nav_ui/`)

Pi'ye seri port (TELEM2) ile bağlı bir Pixhawk'a (ArduCopter) tarayıcıdan A → B görevi yükleyen web
arayüzü. A aracın GPS konumudur; B haritaya tıklanarak veya `enlem, boylam` yapıştırılarak seçilir.
Görev: kalkış → hız → B → iniş (veya RTL). Yüklenen görev Pixhawk'tan geri okunarak doğrulanır.
**Arayüz motor çalıştırmaz ve uçuş modunu değiştirmez**; arm ve AUTO pilotun kumandasındadır.

```
Pixhawk 2.4.8 TELEM2 ── TX→pin10, RX→pin8, GND→pin6 ── Raspberry Pi 4   (5V hattını bağlamayın)
Pixhawk: SERIAL2_PROTOCOL=2, SERIAL2_BAUD=921
```

```bash
# 1) Pi'de UART'ı aç (bir kez), sonra yeniden başlat
sudo pi_setup/enable_uart.sh && sudo reboot

# 2) MAVLink kütüphanesi
python3 -m venv ~/mav && ~/mav/bin/pip install pymavlink pyserial

# 3) Servis (:8090)
cp nav_ui/navui.service ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now navui
```

Tarayıcıda `http://<pi-ip>:8090` veya `http://<hostname>.local:8090`. Harita karoları internetten gelir.

Arazide telefon hotspot'u kullanılır: Pi ve laptop aynı hotspot'a bağlanır.
`sudo pi_setup/add_hotspot.sh "<SSID>"` hotspot'u Pi'ye en yüksek öncelikli ağ olarak ekler.

Ön kontroller (hepsi geçmeden yükleme yapılmaz): Pixhawk bağlı, disarm, GPS 3D fix, ≥ 8 uydu,
mesafe ≤ `NAV_MAX_DIST_KM` (varsayılan 5 km), yükseklik 5–120 m, hız 1–15 m/s.
Ortam değişkenleri: `NAV_DEV` (`/dev/serial0`), `NAV_BAUD` (921600), `NAV_PORT` (8090), `NAV_MAX_DIST_KM`.

Not: servis seri portu sürekli kullanır; başka bir MAVLink programı çalıştırmadan önce
`systemctl --user stop navui`.

## Lisans

[AGPL-3.0](LICENSE). Modeller [Ultralytics YOLO11](https://github.com/ultralytics/ultralytics)'den
dönüştürülmüştür ve AGPL-3.0 lisanslıdır.
