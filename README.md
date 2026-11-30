# ViralCut AI  (v1.14.1)

Aplikasi desktop (PySide6) untuk mengubah video panjang menjadi klip vertikal 9:16 siap upload:
transkripsi Whisper, deteksi klip viral, **smart crop yang mengikuti orang yang sedang berbicara**, **subtitle dinamis per kata**,
**judul/deskripsi/hashtag AI**, dan **thumbnail otomatis**. Video bisa dari file lokal atau link YouTube/URL.

## Instalasi

```powershell
di lakukan 1x 
- python -m venv venv
ulangi ketika buka baru
- Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope Process
- .\venv\Scripts\activate
lakukan 1x saja
- python -m pip install -r requirements.txt
- winget install --id=Gyan.FFmpeg -e
- winget install --id=DenoLand.Deno

python run.py
```

Catatan penting:
- **OpenCV harus 4.x** (`opencv-python>=4.8,<5`). OpenCV 5.x tidak punya detektor wajah yang dipakai aplikasi sehingga crop
  jatuh ke posisi tengah. Jika sudah terpasang 5.x: `python -m pip install "opencv-python>=4.8,<5"`.
- **Whisper**: butuh `huggingface_hub<1.0` (sudah di requirements.txt). Audio didecode lewat FFmpeg.
- **Unduh dari YouTube** membutuhkan yt-dlp terbaru + JavaScript runtime (Deno):
  `python -m pip install -U "yt-dlp[default]"` dan `winget install --id=DenoLand.Deno`
  (setelah itu tutup & buka ulang VS Code/terminal). Jika modul yt-dlp belum ada, aplikasi mencoba memasangnya otomatis.
- FFmpeg harus ada di PATH (atau di `bin/ffmpeg.exe`).

## Fitur baru v1.11.0 - Crop mengikuti orang yang sedang berbicara

Sebelumnya bingkai 9:16 hanya diam di satu wajah (atau tengah). Sekarang bingkai **berpindah ke orang yang sedang bicara**,
dan melompat langsung bila kamera di video sumber berganti (multi-cam).

**Cara kerja (semua lokal, tanpa API, tanpa library baru):**
1. Wajah dideteksi dengan model DNN OpenCV (`models/face_detector/`, sudah disertakan; bila hilang diunduh otomatis sekali,
   dan bila tetap gagal memakai Haar cascade) lalu dilacak per orang.
2. Gerak **mulut** setiap orang diukur. Gerak kepala keseluruhan (mengangguk/menoleh) dihilangkan lebih dulu, jadi tidak
   dianggap sedang bicara. Hanya dihitung saat transkrip menandakan ada suara.
3. Pembicara dipilih dengan aturan anti-bolak-balik: harus menang jelas, cukup lama, dan kamera bertahan minimal
   1,6 detik. Karena offline, kamera mulai bergeser sekitar 0,25 detik **sebelum** orang itu mulai bicara.
4. Saat hening / pembicara di luar layar, kamera bertahan di posisi terakhir. Tidak ada wajah sama sekali -> crop tengah.
5. Jalur kamera dijadikan satu filter `crop` FFmpeg (posisi bergantung waktu), jadi tidak ada render ganda.

**Pengaturan:** Settings -> *Crop 9:16 & Pelacak Pembicara* (mode, kepekaan, waktu tahan, geser halus/potong langsung).
Kotak *Smart Crop 9:16* di AI Clip Generator tetap menjadi saklar utama. Mode lama (satu wajah tetap) masih tersedia.
Thumbnail memakai posisi pembicara di awal klip.

**Memeriksa hasilnya di video Anda (disarankan sebelum render banyak klip):**
```powershell
python tools/speaker_debug.py "D:\video\podcast.mp4" --start 120 --end 180 --transcript "Projects\downloads\transcripts\podcast_transcript.json" --out debug.mp4
```
Buka `debug.mp4`: kotak hijau = pembicara terpilih, kotak abu = orang lain (angka = skor gerak mulut), kotak kuning = bingkai 9:16.
Terminal juga mencetak garis waktu siapa bicara kapan. Bila terlalu sering berpindah: naikkan *Tahan minimal* atau pilih
kepekaan *Rendah*. Bila terlambat/kurang mau berpindah: kepekaan *Tinggi*.

**Batasan yang perlu diketahui:**
- Paling bagus bila wajah dan bibir terlihat jelas. Wajah dari samping / tertutup masker / lebih kecil dari 5% tinggi frame
  tidak diperhitungkan. Pembicara yang tidak terlihat di layar tidak bisa diikuti (kamera bertahan).
- Dua orang bicara bersamaan: kamera tetap pada yang lebih dulu/lebih aktif (tidak membelah layar).
- Transisi halus (dissolve/fade) tidak dikenali sebagai pergantian kamera; hanya potongan keras (cut).
- Menambah waktu render (analisis ± 20-40% dari durasi klip pada PC biasa). Untuk video satu orang bicara, mode
  *Satu wajah terbesar* lebih cepat.
- Uji otomatis: `python -m unittest discover -s tests -v`.

## Perbaikan v1.14.1 - Diagnosis & peningkatan kualitas (klip buram/berblok)

Hasil klip 9:16 yang buram hampir selalu karena **resolusi video sumber rendah**, bukan encoder (CRF 19 / NVENC cq 21):
crop 9:16 dari video 16:9 memakai sebagian lebar frame lalu memperbesarnya ke 1080x1920.

| Sumber | Perbesaran crop 9:16 | Tanpa / dengan potong subtitle 16% |
|---|---|---|
| 1080p | 1,8x / 2,1x | baik |
| 720p | 2,7x / 3,2x | agak lunak |
| 480p | 4,0x / 4,8x | buram |
| 360p | 5,3x / 6,4x | buram & berblok |

- **Peringatan resolusi:** halaman AI Clip Generator menampilkan resolusi sumber + perkiraan perbesaran; setelah
  unduhan ada peringatan bila rendah; saat render peringatan masuk ke ringkasan dan log.
- **Status mesin JavaScript (Settings -> Smart Storage):** tanpa Deno/Node, YouTube sering hanya memberi kualitas rendah
  (<=360p) walau 1080p dipilih. Pasang Deno (Windows: `winget install DenoLand.Deno`) lalu buka ulang aplikasi.
- **Deteksi subtitle bawaan otomatis:** "Sembunyikan subtitle bawaan" kini hanya memotong bagian bawah bila subtitle
  tertanam benar-benar terdeteksi. Tanpa hardsub, gambar tidak diperbesar ~19% lagi (lebih tajam). Detektor sengaja
  sensitif; subtitle berkontras sangat rendah di atas area putih luas bisa terlewat. Matikan lewat
  `source_subtitle_autodetect: false` di settings.json bila ingin selalu memotong.
- Uji: `python -m unittest tests.test_quality -v`.

## Fitur baru v1.14.0 - Layout otomatis untuk segala jenis video

Mode crop baru **🤖 Otomatis** (default pada instalasi baru; untuk yang sudah punya settings, pilih lewat kotak
"Layout 9:16" di halaman AI Clip Generator atau Settings -> Crop 9:16). Tiap SHOT (antar cut kamera) diklasifikasi, lalu
dipilihkan tata letak 9:16 yang cocok; klip berisi beberapa jenis shot tetap di-encode sekali:

| Jenis video | Layout 9:16 |
|---|---|
| 1 orang berbicara, podcast, wawancara | ikuti pembicara (bingkai pindah ke yang bicara; sinkron suara; dua orang berdekatan dibingkai bersama) |
| Stream game / kuliah / tutorial dengan **facecam kecil di pojok** | konten penuh di ATAS (latar blur), facecam diperbesar di BAWAH |
| Tanpa wajah (rekaman layar, slide, gameplay tanpa kamera, b-roll) | seluruh frame tampil utuh di tengah dengan latar blur (tidak ada yang terpotong) |
| 2 orang berjauhan (opsional: "Auto: pakai split-screen") | split-screen atas-bawah |

- Facecam dikenali dari: satu wajah kecil (5-24% tinggi frame), diam di tempat, di area pojok, dan bergerak natural.
  Ikon potret statis di HUD game, podcast banyak orang, dan wajah besar tidak salah dikira facecam.
- Opsi "Sembunyikan subtitle bawaan (potong bagian bawah)" hanya memotong layer pembicara/split; konten layar/game dan
  facecam tidak dipotong.
- Batasan: facecam yang resolusinya sangat kecil akan tampak lembut saat diperbesar; jendela facecam memotong di
  sekitar wajah, jadi sedikit tepi konten game bisa ikut bila kamera berbingkai sempit. Pemilihan klip (hook) tetap
  berbasis transkrip.
- Uji: `python -m unittest tests.test_auto_layout -v`.

## Perbaikan v1.13.2

- **Urutan antrean = urutan Anda mencentang.** Di dialog "Tambah Klip ke Antrean Publikasi", klip yang dicentang pertama
  mendapat jadwal paling awal (dan masuk antrean pertama); sebelumnya urutan mengikuti posisi di daftar (terbaru di atas),
  sehingga Part 3 mendapat jam pertama. Nomor urut `[1]`, `[2]`... tampil di depan klip yang dicentang dan menyesuaikan
  otomatis saat centang dibatalkan. "Pilih semua" mengurutkan menurut nama alami (part1, part2, part3, ..., clip_9, clip_10).
- **Tabel antrean tampil menurut urutan unggah:** yang menunggu/gagal di atas (jadwal paling awal paling atas, lalu yang
  tanpa jadwal menurut urutan masuk), yang sudah terunggah di bagian bawah (terbaru di atas).
- Job yang sudah terlanjur dibuat dengan urutan lama tidak diubah otomatis; hapus lalu tambahkan ulang, atau ubah
  jadwalnya lewat tombol Edit.

## Perbaikan v1.13.1

- **Dialog "Tambah Klip ke Antrean Publikasi":** klip yang sudah ada di antrean (channel mana pun, status apa pun) tidak
  muncul lagi; sebelumnya klip tetap muncul bila baru masuk ke sebagian channel. Ada keterangan "N klip disembunyikan".
  Untuk menambahkan klip yang sudah di antrean satu channel ke channel lain, nyalakan opsi *Tampilkan juga klip yang sudah di
  antrean channel lain* lalu centang channel tujuannya; klip hanya tampil bila belum ada di antrean untuk channel yang dicentang.
  File yang ditambahkan lewat "Tambah file manual" juga dilewati bila sudah ada di antrean.

## Fitur baru v1.13.0

**1. Banyak channel YouTube (halaman Publish)**
- Kartu akun kini berisi daftar channel: **➕ Tambah Channel**, **✏️ Ganti Nama**, **🔄 Hubungkan Ulang**, **🗑️ Hapus Channel**.
  Ulangi Tambah Channel dan pilih akun/channel Google lain di browser. Token lama (satu akun) otomatis menjadi "Channel
  utama" dan job lama diarahkan ke sana; tidak ada yang hilang.
- Saat **Tambah Klip**, centang satu atau lebih channel tujuan: tiap klip dibuatkan satu unggahan per channel
  (pasangan klip+channel yang sudah ada dilewati). Jadwal: jarak antar video, ditambah **jeda antar channel** (0 = serentak).
- Tabel antrean punya kolom **Channel**; tombol Edit bisa memindahkan unggahan yang menunggu/gagal ke channel lain.
- Tiap channel mengingat Client ID/Secret yang dipakai saat otorisasi (refresh token terikat ke Client ID itu). Kuota API
  YouTube dihitung per project Google Cloud: bila ingin kuota terpisah per channel, tempel Client ID/Secret dari project
  lain sebelum menambah channel berikutnya. Semua akun harus terdaftar sebagai Test users di OAuth consent screen.
- Data akun: `youtube_accounts.json` (rahasia, jangan dibagikan; `youtube_token.json` lama tidak dihapus).
- Uji: `python -m unittest tests.test_multi_channel -v`.

**2. Mode split-screen di AI Clip (dua pembicara atas-bawah)**
- Settings -> Crop 9:16 -> Mode crop -> **Split-screen: dua orang ditumpuk atas-bawah**.
- Per shot dipilih dua orang (skor bicara tertinggi, tidak tumpang-tindih); yang di kiri frame tampil di atas, yang di kanan
  di bawah. Tiap setengah layar 1080x960 mengikuti wajahnya (halus, dengan zona mati). Orang yang sedang diam tetap tampil
  agar lawan bicara terlihat.
- Bila hanya satu orang terlihat (close-up, atau salah satu pergi/tertutup > 1 dtk), bagian itu otomatis memakai crop
  pembicara biasa; peralihan layout terjadi dalam satu kali encode. Tanpa dua orang sama sekali, klip memakai mode pembicara.
- Trim subtitle bawaan tetap bekerja, thumbnail memakai susunan split. Uji: `python -m unittest tests.test_split_screen -v`.

**3. Review Film: hapus film unduhan setelah render**
- Kotak centang **🗑️ Hapus film hasil unduhan setelah semua part selesai dirender**. Hanya berlaku untuk film yang diunduh
  lewat link dan hanya bila SEMUA part berhasil. File yang Anda pilih dari komputer sendiri tidak pernah dihapus (pengaman:
  hanya file di dalam folder unduhan aplikasi). Transkrip (kecil) dipertahankan; thumbnail tetap bisa diedit di Video Editor.
  Setelah dihapus, render ulang butuh unduhan baru. Uji: `python -m unittest tests.test_review_cleanup -v`.

## Perbaikan v1.12.1

- **Narasi LLM di Review Film lebih tahan galat:** balasan JSON yang rusak (mis. tanda kutip ganda di dalam narasi, koma
  berlebih, terpotong) kini diselamatkan per item, bukan dibuang seluruhnya; ada percobaan ulang otomatis dengan suhu lebih
  rendah, dan prompt melarang tanda kutip ganda. Hanya beat yang benar-benar tak terbaca yang memakai narasi offline.
- **Review Film lewat link:** tempel link (YouTube atau situs yang didukung yt-dlp) lalu "Unduh dari Link". Judul & tahun
  film ditebak dari nama file/judul video (mis. "Lk21 Nonton The Wailing (2024) Sub Indo" -> "The Wailing", 2024) dan bisa diedit.
- **Review tanpa link sumber:** deskripsi review yang dipublish tidak memuat link film; diganti `🎬 Film: <judul> (<tahun>)`.
- **Kartu judul 9:16 tidak terpotong:** teks dibungkus & ukuran font menyesuaikan lebar layar (maks 3 baris, dipangkas
  dengan elipsis bila sangat panjang).
- **Link sumber di deskripsi YouTube:** link kini ditulis di baris sendiri (format paling andal agar YouTube menjadikannya
  tautan). Di dialog Edit Unggahan (Publish) dan Video Editor ada pratinjau link yang bisa diklik untuk memeriksa tujuannya.
  Catatan: YouTube hanya menampilkan link deskripsi sebagai tautan yang bisa diklik untuk kanal yang sudah diverifikasi
  (verifikasi telepon, youtube.com/verify).
- Uji: `python -m unittest tests.test_review_fixes -v`.

## Penyempurnaan pelacak pembicara v1.12.0 (3 orang atau lebih)

Perbaikan pada `app/core/speaker_tracker.py` (pengaturan baru di Settings -> Crop 9:16 & Pelacak Pembicara):
- **Sinkron suara-mulut:** tiap wajah dinilai dari korelasi gerak mulutnya dengan naik-turun suara di klip. Orang yang
  tertawa/mengangguk (gerak besar tapi tidak sinkron dengan suara) tidak lagi mengalahkan pembicara asli.
- **Tanpa transkrip pun jalan:** bila tidak ada transkrip, aktivitas suara dideteksi dari audio klip.
- **Bug dwell diperbaiki:** calon pembicara baru kini harus menang berturut-turut; sebelumnya kemunculan acak yang
  berjauhan bisa menumpuk dan memicu perpindahan palsu.
- **Shot tanpa pembicara:** setelah cut kamera ke shot yang sunyi/reaksi, bingkai membingkai wajah paling menonjol di shot
  itu (sebelumnya mewarisi posisi shot sebelumnya, bisa membingkai ruang kosong). Pembicara juga diputuskan ulang di tiap cut.
- **Bingkai dua orang (opsional, default aktif):** pada percakapan cepat bolak-balik, bila dua orang yang baru bicara cukup
  dekat untuk muat dalam satu bingkai 9:16, kamera berhenti di tengah keduanya, tidak ayun kiri-kanan. Bila berjauhan,
  kamera tetap berpindah ke pembicara.
- **Resolusi analisis 960 px** (sebelumnya 640) agar mulut wajah kecil pada shot lebar lebih terukur.
- Uji: `python -m unittest tests.test_speaker_decisions tests.test_speaker_e2e -v`.

## Fitur baru v1.12.0 - Review Film otomatis

Menu baru **🎥 Review Film**: film/video panjang -> beberapa part ulasan berdurasi sedang (±3 / ±6 / ±10 menit)
dengan narasi, suara narator, teks di layar, judul/deskripsi/hashtag, dan thumbnail 16:9 (atau 9:16 dengan latar blur).

Alur: pilih film (+ subtitle `.srt/.vtt`, disarankan) -> isi judul & catatan sinopsis/tokoh -> **1. Buat Rencana & Naskah**
-> periksa/edit narasi di tabel (hapus centang untuk membuang cuplikan) -> **2. Render Review**. Hasil otomatis tercatat di
Video Editor, Export History, dan Publish (review 16:9 tidak diberi tag #Shorts).

Cara kerja:
- **Analisis lokal (tanpa token):** pergantian gambar (FFmpeg `scene`), kurva energi audio (numpy), dialog & kata emosional
  -> tiap adegan diberi skor 0-100. Hasil analisis disimpan di cache (`transcripts/<film>_review_analysis.json`).
- **Perencana:** film dibagi ke chapter berurutan; dari tiap slot waktu diambil adegan terbaik, sehingga review mengikuti
  alur film. Mode *tanpa spoiler* hanya memakai ±72% awal film. Logo studio & kredit dibuang.
- **Narasi:** LLM (penyedia yang sama dengan AI Metadata) atau templat offline. AI hanya menerima dialog + catatan Anda,
  BUKAN gambar, jadi isi catatan (sinopsis, nama tokoh) sangat memengaruhi kualitas. Selalu periksa naskah sebelum render.
- **Render:** suara film direndahkan selama narasi lalu kembali penuh; narasi juga tampil sebagai teks. Suara narator memakai
  `edge-tts` (gratis, butuh internet; `python -m pip install edge-tts`). Tanpa edge-tts, narasi tampil sebagai teks saja.
- Uji otomatis tanpa GUI: `python -m unittest tests.test_review_core -v` (butuh FFmpeg).

Catatan hak cipta: cuplikan film umumnya milik pihak lain. Ulasan yang kuat bertumpu pada komentar/analisis Anda sendiri
(edit narasi!), memakai cuplikan seperlunya, dan tetap bisa terkena Content ID/klaim hak cipta. Periksa kebijakan platform.

## Fitur v1.10.0

### Edit thumbnail manual
- **Video Editor -> 🎨 Edit Manual...**: pratinjau langsung; ganti gaya, palet, judul, **latar**, **ikon/stiker/logo**, badge
  (gambar dari koleksi asset atau file mana pun), teks badge, warna judul/sorot, ukuran & sudut ikon, dan hidup-matikan
  watermark. **Klik pada pratinjau** untuk menaruh ikon di posisi itu. Pilihan disimpan per klip di `.meta.json`, jadi
  mengedit judul nanti tidak menghilangkan pilihan manual Anda.
- **Settings -> Thumbnail**: *Ikon/logo tetap* dan *Latar tetap* untuk semua klip baru; pratinjau memakai frame klip asli
  terbaru bila ada. Tombol **Ambil API key gratis** dan **Coba lagi sekarang** untuk asset AI (HTTP 402 berarti layanan
  meminta API key; sementara itu thumbnail tetap memakai asset yang ada).

### Durasi klip sampai 155,4 detik
- **Settings -> Deteksi Klip & Durasi** (sebelumnya hanya bisa lewat settings.json): preset Short ringkas/sedang/panjang
  (maks 155,4 detik), durasi min/maks, skor minimum, jumlah klip.
- **AI Clip Generator -> ✂️ Potong Manual / ✏️ Ubah Waktu / 🗑 Hapus**: tentukan awal & akhir sendiri (mm:ss atau detik).
  Rentang lebih dari 155,4 detik dibagi otomatis menjadi Part 1, Part 2, ... di batas kalimat (bisa dimatikan).
- Render selalu memastikan tidak ada klip yang melebihi 155,4 detik.

## Fitur v1.9.0

### Link video sumber di deskripsi publish (diperbaiki)
- Link dicari lewat rantai: catatan video (path dibandingkan dalam bentuk baku, jadi `/` dan `\\` sama) -> project yang sama
  -> tebakan dari ID YouTube di akhir nama file unduhan (`judul_<ID>.mp4`). Project lama terisi otomatis saat aplikasi dibuka.
- Saat **unggah**, deskripsi job diperiksa lagi dan link ditambahkan bila belum ada (idempoten), jadi antrean yang dibuat
  sebelum link diketahui tetap benar.
- **My Projects -> tombol 🔗** untuk mengisi/mengubah link sumber; deskripsi di antrean yang belum terunggah ikut diperbarui.
- Import file lokal: kolom link otomatis terisi bila nama file mengandung ID YouTube, dan Anda diperingatkan bila dikosongkan.
  Link dari tebakan nama file sebaiknya diperiksa sekali lewat tombol 🔗.

### Thumbnail unik per klip (lokal, hemat token)
- 6 tata letak: Klasik, Bingkai warna, Judul bertumpuk, Pita diagonal, Badge ledakan, Neon gelap; 8 palet warna.
  Klip berurutan otomatis mendapat gaya berbeda; gaya tiap klip disimpan di `.meta.json` (seed) sehingga hasilnya stabil.
- Di **Video Editor** ada pilihan *Gaya thumbnail klip ini* dan tombol **🎲 Acak** per klip.
- **Watermark** (Settings -> Thumbnail): teks dan/atau logo PNG, 6 posisi, transparansi, ukuran. Posisi pindah otomatis
  ke sisi lain bila menabrak judul.
- **Asset**: folder penyimpanan bisa diatur (default `assets/thumbnails`). Subfolder `backgrounds/`, `overlays/`, `badges/`,
  `frames/`; tambah file sendiri lewat tombol **➕ Tambah asset** atau salin manual. Tanpa asset pun thumbnail tetap dibuat
  dengan bentuk bawaan aplikasi.
- **AI hanya membuat asset** (latar + stiker) lewat Pollinations (gratis; prompt disusun lokal, tanpa LLM). Dibuat di latar
  belakang saat render. Bila kuota habis/jaringan gagal, aplikasi mencatat masa istirahat dan memakai asset yang ada.
  Pilih **"Hanya koleksi asset sendiri"** untuk mode sepenuhnya offline.

## Fitur v1.7.0

- **Unduhan YouTube lebih tahan HTTP 403.** Bila YouTube memblokir satu "player client", aplikasi otomatis mencoba beberapa
  metode lain; jika semua gagal, yt-dlp diperbarui ke versi nightly lalu dicoba sekali lagi (bisa dimatikan di Settings).
  Opsi tambahan di Settings -> Smart Storage: **pakai cookies dari browser** (Chrome/Edge/Firefox/Brave) bila YouTube meminta login.
- **Folder penyimpanan per video.** Di AI Clip Generator ada kolom "Simpan klip di folder". Default-nya folder rekomendasi
  `<folder output di Settings>/<nama video>`, jadi hasil video berbeda tidak bercampur. Bisa diganti lewat "Pilih Folder...";
  bila folder sudah berisi klip, Anda diminta konfirmasi. Video Editor, Export History, dan Publish tetap menemukan klip di folder mana pun.
- **Subtitle: posisi manual + 6 gaya.** Settings -> Subtitle: slider tinggi (5-95% dari atas) dan geser horizontal (-40..+40%),
  pratinjau ikut berubah. Gaya: Hormozi, Satu kata, **Kotak**, **Progresif**, **Neon**, **Bersih**. Warna baru: merah, ungu.
- **AI Metadata dengan API gratis.** Settings -> AI Metadata -> pilih penyedia: Ollama (lokal), **Groq**, **Google Gemini**,
  **OpenRouter** (model :free) atau API kustom. Tombol "Ambil API key gratis" membuka halaman pendaftarannya; API key disimpan per
  penyedia. Permintaan yang kena batas kuota (429) dicoba ulang otomatis; bila tetap gagal, aplikasi memakai mode offline.
  Yang dikirim ke penyedia hanya teks transkrip klip. Kuota & nama model gratis sering berubah: bila model ditolak, ganti nama modelnya.

## Fitur v1.6.0

### 📁 My Projects
Daftar semua project: nama, tanggal, video sumber, dan status (belum ditranskripsi / siap deteksi / selesai / video mentah sudah dibersihkan).
- **▶ Lanjutkan** membuka project di AI Clip Generator; transkrip yang sudah ada dipakai lagi.
- **📤 Publish** mengirim klip project itu ke antrean publikasi. **✏️** ganti nama. **🗑** hapus project dari daftar
  (video, transkrip, dan klip di disk TIDAK dihapus).
- Klip hasil render kini dicatat di database, jadi tetap terhubung ke project-nya walau aplikasi ditutup.

### 📤 Publish (YouTube)
Antrean unggahan dengan judul/deskripsi/hashtag dari AI Metadata (bisa diedit), jadwal, dan progres unggahan.
- **Privasi per video: Privat (DEFAULT) / Tidak publik (unlisted) / Publik.** Memilih Publik selalu meminta konfirmasi.
- Item berjadwal berjalan otomatis **selama aplikasi terbuka**; item tanpa jadwal diunggah manual (tombol Unggah).
- Unggahan resumable (potongan 8 MB) dan lanjut otomatis bila koneksi putus sebentar. Tanpa library tambahan.
- Login memakai OAuth Google "Desktop app". Token disimpan lokal di `youtube_token.json`; Client ID/Secret di `settings.json`.

**Menyiapkan Client ID (sekali saja, gratis):**
1. console.cloud.google.com -> buat project.
2. APIs & Services -> Library -> aktifkan **YouTube Data API v3**.
3. OAuth consent screen -> External -> tambahkan akun Google Anda di **Test users**.
4. Credentials -> Create credentials -> OAuth client ID -> **Desktop app**.
5. Salin Client ID & Client Secret ke halaman Publish -> **Hubungkan YouTube**.

Catatan: project Google yang belum lolos audit YouTube kadang memaksa video menjadi privat; aplikasi akan menampilkan
peringatan di kolom Keterangan bila privasi yang diterima YouTube berbeda dari yang Anda pilih. Kuota harian API juga terbatas.
Unggah ke platform lain (TikTok, Instagram, Facebook) belum tersedia.

## Fitur v1.4.0

1. **Smart Storage & Auto-Cleanup** (Settings -> Smart Storage)
   - Video mentah hasil unduhan otomatis dihapus setelah *semua* klip selesai dirender.
   - Aman: hanya file di `Projects/downloads` yang pernah dihapus. Video lokal Anda tidak pernah disentuh.
   - Video mentah dipertahankan bila ada klip yang gagal / render dibatalkan.
   - Opsi: hapus juga transkrip, batas kualitas unduhan (720p/1080p/terbaik), tombol bersihkan sisa unduhan
     dan hapus semua video unduhan, serta tampilan ukuran folder unduhan.
2. **AI Metadata Generator** - judul clickbait positif, deskripsi + CTA, dan hashtag dari transkrip tiap klip.
   - Mode default **offline (heuristik)**, tanpa model/API.
   - Mode opsional **LLM** (Ollama lokal atau API kompatibel OpenAI). Jika gagal -> otomatis kembali ke offline.
   - Hasil disimpan di samping klip: `*.txt` (siap salin) dan `*.meta.json`.
3. **Subtitle Dinamis** - per kata (word-level timestamps), gaya Hormozi: teks tebal + outline hitam,
   kata aktif berwarna + animasi pop-up, di tengah layar 1080x1920. Gaya/warna/font/ukuran/posisi diatur di
   Settings, lengkap dengan **tombol Pratinjau**. Font kustom: salin `.ttf/.otf` ke `assets/fonts/`.
4. **AI Thumbnail** - memilih frame terbaik (tajam, wajah jelas, mata terbuka, ekspresi) dari detik-detik awal
   klip (diambil dari video sumber, bebas subtitle), lalu menambah teks judul tebal dengan penempatan menghindari wajah.
   Hasil: `*_thumb.jpg`. Frame dasar disimpan di `_assets/` agar thumbnail bisa diedit ulang dari tab Video Editor.

Tambahan: render berjalan di thread terpisah (UI tidak membeku) dengan progress & tombol batal, encoder GPU NVENC
otomatis dengan fallback CPU, output 1080x1920, validasi hasil render, dan face tracking kini hanya memindai
rentang klip (jauh lebih cepat).

## Catatan transkrip lama
Transkrip yang dibuat sebelum v1.4.0 tidak punya timestamp per kata; subtitle tetap jalan dengan estimasi waktu.
Untuk ketepatan per kata, jalankan **Transkripsi Whisper** ulang.

## Struktur
```
app/core/   ffmpeg_engine, subtitle_renderer (ASS), metadata_generator, thumbnail_generator,
            render_pipeline, url_downloader, transcription, face_tracker, speaker_tracker, face_detect,
            camera_path, clip_sidecar ...
app/ui/     dashboard, import, clip generator, video editor, export history, settings
app/utils/  settings_manager, storage_manager, cv_support, path_manager, logger
models/     face_detector/ (model deteksi wajah DNN, ~10 MB)
tools/      speaker_debug.py (pratinjau pelacak pembicara)
tests/      uji otomatis logika jalur kamera & filter suara
```

## Kredit sumber video otomatis (v1.8.0)
Jika video diambil dari link (YouTube/URL), link aslinya disimpan bersama project. Saat klip ditambahkan ke antrean
Publish, deskripsi otomatis memuat baris "🎬 Klip diambil dari video asli ... 🔗 Tonton video lengkapnya: <link>"
(disisipkan sebelum hashtag). Untuk file lokal, isi kolom "Link video asli (opsional)" di tab File Lokal.
Bisa dimatikan lewat checkbox di halaman Publish. Deskripsi tetap bisa diedit manual lewat tombol Edit.

## Jadwal pintar & statistik (v1.14.2)
- **Tambah Klip → Jadwal pintar**: maksimal N unggahan per channel per hari di jam yang Anda tentukan (default 12:00, 18:00, 20:00), hari penuh dilewati, dan opsi "satu klip hanya ke satu channel" agar tidak ada konten kembar antar channel.
- **Publish → 📊 Perbarui Statistik**: mengambil views/like/komentar video terunggah (scope `youtube.readonly` yang sudah ada, tanpa hubungkan ulang) dan menampilkan ringkasan klip terbaik/terendah serta rata-rata views per jam unggah. Retensi tidak ikut (butuh YouTube Analytics API).

## Teks hook & awal klip yang lebih rapat (v1.14.3)
- Di **AI Clip Generator** ada opsi **🎯 Teks hook di 3 detik pertama**. Kalimat pembuka klip (dipersingkat) tampil besar di kotak berwarna di bagian atas layar selama ±3 detik, mengikuti warna sorot subtitle.
- Awal klip dipangkas otomatis dari hening dan kata pengisi ("eh", "hmm", "jadi", "nah", ...), maksimal 2,5 detik, dan hanya bila klip masih cukup panjang.
- Pengaturan lanjutan di `settings.json`: `hook_overlay_enabled`, `trim_leading_filler`, `hook_overlay_seconds` (default 2.8), `hook_overlay_y_percent` (default 22).

## Pengarah topik per channel (v1.14.4)
- **Publish → ⚙ Pengaturan → 🧭 Topik Channel** (atau tombol "Atur topik…" di dialog Tambah Klip): isi topik tiap channel dengan kata dipisah koma. Tombol "💡 Saran" mengisi dari judul video channel itu sebelumnya.
- Di **Tambah Klip**, opsi **🧭 Arahkan klip ke channel yang topiknya cocok** menaruh tiap klip hanya di channel yang cocok. Klip yang tidak cocok bisa dilewati atau dibagi rata.
- Klip ragu-ragu dapat dinilai AI lokal (Ollama): Settings → AI Metadata → LLM → Ollama. Jawaban disimpan di `topic_cache.json`. Tanpa AI, pengarah memakai kata kunci saja.
- **🧭 Cek Topik** (halaman Publish): mencocokkan SEMUA video di antrean, termasuk yang sudah terunggah, dengan topik channel. Hasilnya muncul di kolom **Topik**, plus ringkasan per topik (jumlah video, views) dan daftar video yang diunggah ke channel yang kurang cocok. Video tidak bisa dipindah antar channel di YouTube.

## Pemasang otomatis & pindah laptop (v1.14.5)
- **Laptop baru:** salin folder aplikasi, klik kanan zip -> Extract All, lalu klik dua kali **PASANG.bat** (setujui izin Administrator).
  Pemasang akan: mengaktifkan Windows Long Paths, memasang Python 3.11, FFmpeg dan Deno lewat winget, membuat `.venv`,
  memasang `requirements.txt`, memeriksa semua modul, dan membuat pintasan **ViralCut AI** di Desktop.
  Aman diulang bila terputus (yang sudah terpasang dilewati). Log: `installer\install_log.txt`.
- **Jalankan:** pintasan Desktop (tanpa jendela hitam) atau `JALANKAN.bat` (dengan jendela hitam, untuk melihat error).
- **Bawa data lama:** di laptop lama `PINDAH-DATA.bat` -> 1 (cadangkan: pengaturan, channel YouTube, antrean, riwayat);
  di laptop baru `PINDAH-DATA.bat` -> 2 (pulihkan). File cadangan berisi token login YouTube: jangan dibagikan.
- Butuh internet saat pemasangan (PyTorch + PySide6 sekitar 2-3 GB). Tidak perlu PowerShell Activate/execution policy.

## Gerak otomatis (v1.15.0)
- Di AI Clip Generator: centang **🎬 Gerak otomatis (zoom punch-in + ganti sudut)** dan pilih gaya Halus / Normal / Dinamis.
- **Punch-in:** zoom halus (+6-12%) saat angka, kata emosional ("rahasia", "uang", "ternyata", ...) atau kalimat tanya/seru diucapkan.
- **Ganti sudut:** bergantian shot lebar dan dekat tiap 3.5-7 detik, selalu dipotong di jeda ucapan (bukan di tengah kata).
- Detik 0-3 dibiarkan lebar (teks hook tampil), detik terakhir tenang. Layout split-screen tidak di-zoom.
- Semua dihitung dari transkrip klip dan dijadikan satu filter FFmpeg (tambahan waktu render sekitar 10%). Kode: `app/core/motion_plan.py`.

## B-roll otomatis (v1.15.1)
- Di AI Clip Generator: centang **🎞 B-roll otomatis**, isi **API key Pexels** (gratis: tombol 🔑 Ambil key gratis, daftar di pexels.com/api), klik **Tes key**.
- Saat render, aplikasi memilih 1-3 kalimat yang punya hal visual (uang, kota, kantor, rumah, ...), mencari video portrait di Pexels,
  lalu menempelkannya penuh layar ±2,4 detik. Suara pembicara tetap jalan; subtitle dan teks hook tetap di atasnya.
- Kata kunci: AI lokal (Ollama) bila "AI metadata = LLM" aktif di Settings, selain itu kamus bawaan. Kalimat abstrak dilewati.
- Video diunduh ke `Projects/broll_cache` (dipakai ulang). Gagal/offline/kuota habis -> klip tetap jadi tanpa B-roll.
- Pexels gratis untuk komersial tanpa atribusi wajib; kredit tiap B-roll dicatat di metadata klip. Kuota 200 permintaan/jam.

## Sumber B-roll lain & info transkripsi Whisper (v1.15.2)
- **B-roll** kini bisa dari **Pexels**, **Pixabay** (API key gratis, langsung muncul setelah daftar) atau **Folder sendiri** (tanpa key:
  taruh video stok di satu folder, beri nama sesuai isi, mis. `money_1.mp4`, `city_traffic.mp4`, `kantor/rapat.mp4`).
  Video landscape ditaruh di tengah dengan latar blur. Pilih sumber di AI Clip Generator, klik **Tes**.
- **Transkripsi Whisper** sekarang menampilkan rincian di bawah bilah loading: tahap (unduh model / muat model / baca audio /
  transkripsi), perangkat (CPU atau GPU), durasi audio, persen selesai, kecepatan x real-time, waktu berjalan, perkiraan sisa,
  dan peringatan bila model terlalu berat untuk komputer. Ada tombol **Batalkan**.
- Percepatan: GPU NVIDIA dipakai otomatis (installer memasang pustaka CUDA), semua thread CPU dipakai, jeda hening dilewati (VAD),
  beam=1 untuk model medium/large di CPU, dan `condition_on_previous_text=False` agar Whisper tidak terjebak mengulang kalimat.
  Bila GPU gagal, otomatis lanjut di CPU. Pengaturan opsional di settings.json: `whisper_device` (auto/cpu/cuda),
  `whisper_beam_size`, `whisper_vad`.
- Model besar di CPU sangat lambat (large ≈ 1,5-2x lama video, bisa berjam-jam). Untuk podcast panjang tanpa GPU, pakai `small`.

## Unduh model Whisper (v1.15.3)
- Model Whisper kini diunduh dengan pengunduh sendiri (bukan unduhan bawaan yang bisa menggantung di 0 MB): progres nyata,
  dilanjutkan dari byte terakhir, otomatis diulang bila macet >25 detik, lalu mencoba alamat cadangan (hf-mirror.com).
  Model disimpan di `models\whisper\<nama>` dan tidak diunduh ulang.
- Unduh manual (bila jaringan memblokir HuggingFace): ambil semua berkas dari https://huggingface.co/Systran/faster-whisper-small/tree/main
  (ganti `small` sesuai model) dan taruh di `models\whisper\small\` (minimal model.bin, config.json, tokenizer.json, vocabulary.*).
- Alamat sendiri: isi `whisper_hf_endpoint` di settings.json bila punya cermin lain.

## Thumbnail ke YouTube (v1.15.4)
- Sebelumnya aplikasi membuat file `_thumb.jpg` tetapi tidak pernah mengirimnya ke YouTube. Kini thumbnail otomatis dikirim tepat setelah
  video terunggah (YouTube API `thumbnails.set`). Gagal kirim thumbnail TIDAK menggagalkan unggahan; alasannya tampil di kolom Keterangan.
- Video yang sudah terunggah: tombol **🖼 Kirim Thumbnail** di halaman Publish (pilih baris, atau tanpa pilihan untuk semua yang belum).
  Dibatasi 100 video per proses karena tiap thumbnail memakai 50 unit kuota YouTube API (kuota harian bawaan 10.000, dibagi dengan unggahan).
- Syarat dari YouTube: channel harus **terverifikasi nomor telepon** (youtube.com/verify). Bila belum, pesannya akan menjelaskan;
  setelah verifikasi klik 🖼 Kirim Thumbnail lagi. Tidak perlu menghubungkan ulang channel.
- Matikan kirim otomatis: `"youtube_set_thumbnail": false` di settings.json.

## Thumbnail otomatis untuk video lama (v1.15.5)
- Opsi **Kirim thumbnail otomatis ke video yang sudah terunggah** (halaman Publish, aktif secara default): tiap ±10 menit aplikasi
  mengirim thumbnail ke video terunggah yang belum punya, maksimal 80 per hari (kuota YouTube API). Berhenti sendiri bila kuota habis
  atau channel belum terverifikasi, lalu mencoba lagi besok. Aplikasi harus terbuka. Tombol 🖼 Kirim Thumbnail tetap ada untuk kirim manual.

## Kategori channel di tabel Publish (v1.15.6)
- Di atas tabel antrean ada tab per channel: **Semua**, **@Channel1**, **@Channel2**, ... (dengan jumlah klip). Klik tab untuk melihat antrean satu channel saja.
- Dropdown di kanan menyaring status: Semua / Menunggu / Terunggah / Gagal. Pilihan tab dan status diingat saat aplikasi dibuka lagi.
- Tombol **Unggah Semua** hanya memproses klip Menunggu milik channel pada tab yang aktif (namanya ikut berubah, mis. "Unggah Semua (@Inspiranesia)").

## Review Film tanpa suara film (v1.15.7)
Suara asli film **tidak pernah** dipakai di hasil render (tidak ada input audio film sama sekali). Yang terdengar hanya
narator TTS kita; bila narasi suara dimatikan hasilnya hening. Narator kini menjadi *pencerita*: tiap cuplikan diceritakan
dengan kata-kata sendiri berdasarkan subtitle/dialog + catatan sinopsis, berurutan agar alurnya nyambung, tanpa mengutip dialog
kata demi kata. Isi **subtitle (.srt/.vtt)** atau **catatan sinopsis & nama tokoh** supaya cerita akurat. Narasi AI (Ollama dll.)
jauh lebih baik daripada narasi offline. Catatan jujur: membuang suara mengurangi risiko klaim hak cipta audio, tetapi gambar
film tetap milik pemegang hak sehingga klaim visual masih mungkin; jangan unggah film utuh.

## Unggah ke TikTok (v1.15.7)
Kartu **🎵 TikTok** di halaman Publish: hubungkan banyak akun TikTok, tiap akun punya tab sendiri, dijadwalkan otomatis
(jadwal pintar, topik per akun, satu klip ke banyak akun) sama seperti YouTube. Dua mode per akun: *Langsung posting* (Direct
Post) atau *Kirim ke draf* (masuk Kotak Masuk TikTok). Panduan langkah demi langkah: tombol **📖 Panduan TikTok** atau
`TIKTOK_GUIDE.md`. Aturan TikTok: sebelum app lolos audit, video lewat API otomatis PRIVAT.
