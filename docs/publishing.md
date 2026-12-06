# Akun, watermark, dan jadwal posting

Fitur ini memakai OAuth dan API resmi, bukan sesi login browser atau password akun. Buka **Posting & akun** untuk menyiapkan koneksi. Belum ada akun atau kredensial bawaan.

## Menghubungkan YouTube

1. Buat project di Google Cloud, aktifkan **YouTube Data API v3**, dan siapkan OAuth consent screen. Untuk aplikasi berstatus Testing, daftarkan akun sebagai test user.
2. Buat OAuth client bertipe **Desktop app**. Masukkan Client ID dan Client secret jika diberikan ke pengaturan YouTube di ClipForge.
3. Klik **Hubungkan akun**, login di browser melalui Google, pilih channel, dan izinkan `youtube.upload` serta `youtube.readonly`. Callback loopback ditangani engine di `http://127.0.0.1:8788/api/social/callback/youtube`.
4. Pastikan channel yang muncul adalah tujuan yang diinginkan. Beberapa channel dapat dihubungkan lewat login terpisah. Token refresh memungkinkan pengiriman terjadwal tanpa login ulang selama izin masih berlaku.

Project API yang belum lolos audit dibatasi unggahan privat oleh YouTube. Pengaturan “sudah lolos audit” hanya menentukan opsi yang ditawarkan aplikasi; pengaturan ini tidak memberikan persetujuan dari platform. Status akhir memeriksa privasi yang benar-benar dikembalikan YouTube. OAuth testing juga dapat membatasi umur refresh token.

Versi posting dirender vertikal 9:16, H.264/AAC. YouTube menentukan klasifikasi Shorts; penempatan sebagai Shorts tidak dapat dijamin dengan flag API tersendiri. Pilih judul, deskripsi, hashtag, privasi, kategori penonton anak-anak, dan pengungkapan konten sintetis secara manual.

Sumber: [Google OAuth untuk Desktop](https://developers.google.com/identity/protocols/oauth2/native-app), [YouTube videos.insert](https://developers.google.com/youtube/v3/docs/videos/insert), [Resumable upload](https://developers.google.com/youtube/v3/guides/using_resumable_upload_protocol).

## Menghubungkan TikTok

1. Daftarkan aplikasi **Desktop** di TikTok for Developers. Aktifkan Login Kit dan Content Posting API / Direct Post dengan scope `user.info.basic` dan `video.publish`.
2. Daftarkan callback **persis** `http://127.0.0.1:8788/api/social/callback/tiktok` di Login Kit Desktop. Jika port engine berubah, gunakan alamat yang ditampilkan ClipForge. Login Kit Web memiliki aturan callback berbeda.
3. Isi Client key dan Client secret, lalu hubungkan akun melalui halaman resmi TikTok. ClipForge memakai PKCE dan state sekali pakai yang habis setelah 10 menit.
4. Sebelum posting, aplikasi membaca info creator terbaru: nama, opsi privasi, batas durasi, serta izin komentar/duet/stitch. Privasi tidak dipilih otomatis. Interaksi juga tidak dinyalakan otomatis. Pilih jenis konten promosi bila ada, lalu setujui Music Usage Confirmation dan Branded Content Policy bila relevan.

**Batasan penting:** API TikTok melarang watermark/branding tambahan. Versi posting TikTok dirender ulang dari sumber dengan watermark tambahan dimatikan; subtitle tetap mengikuti pengaturan clip. Watermark yang sudah berada pada sumber asli tidak dihapus. Untuk file dengan nama akun TikTok, gunakan **Unduh dengan watermark**. Klien yang belum diaudit hanya bisa mengirim `SELF_ONLY`; TikTok juga mewajibkan akun privat saat pengujian klien yang belum diaudit. Audit publik memiliki syarat kelayakan produk: utilitas internal untuk akun pribadi/tim dan menyalin sembarang konten platform lain dinyatakan tidak dapat diterima. Jangan menganggap aplikasi lokal ini otomatis memenuhi syarat audit.

Sumber: [Login Kit Desktop](https://developers.tiktok.com/docs/en/login-kit-desktop), [Pedoman posting dan watermark](https://developers.tiktok.com/docs/en/content-sharing-guidelines), [Direct Post](https://developers.tiktok.com/docs/en/content-posting-api-reference-direct-post), [Media transfer](https://developers.tiktok.com/docs/en/content-posting-api-media-transfer-guide), [Creator info](https://developers.tiktok.com/docs/en/content-posting-api-reference-query-creator-info), [Status posting](https://developers.tiktok.com/docs/en/content-posting-api-reference-get-video-status).

## Memakai fitur pada clip

1. Selesaikan pembuatan clip, lalu buka **Watermark & posting** pada hasil yang dipilih.
2. Pilih unduhan, YouTube Shorts, atau TikTok. Untuk posting, pilih akun terhubung. Nama watermark YouTube diisi dari handle/nama channel dan bisa diubah.
3. Klik **Siapkan preview**. Aplikasi merender versi baru dari video sumber dengan subtitle; render awal tetap tersedia. Periksa video yang benar-benar akan dikirim.
4. Isi caption/deskripsi dan hashtag. Hashtag hanya dinormalisasi dengan awalan `#` dan duplikat dihapus; tidak ada hashtag yang diciptakan otomatis.
5. Tentukan privasi dan metadata platform, pilih **Kirim sekarang** atau **Jadwalkan**, lalu setujui unggahan spesifik ke akun yang ditampilkan.
6. Pantau **Posting & akun**. Jadwal yang belum mulai diunggah dapat dibatalkan. Periksa status ketika proses platform belum selesai atau hasil pengiriman tidak pasti.

**Watermark semua clip** di Pengaturan video & subtitle berlaku untuk semua clip pada proses video berikutnya. Teks maksimal 60 karakter. Mode berpindah posisi menambahkan nama yang berganti posisi setiap 5 detik dan penanda tipis di tengah; mode tetap menempatkan nama di bagian atas. Watermark dibakar ke piksel, tetapi masih dapat dipotong/dihapus dengan penyuntingan. Tidak ada jaminan anti-hapus mutlak.

## Jadwal dan pemulihan

- Waktu dipilih dalam zona waktu perangkat dan disimpan dengan offset waktu. Pengiriman dilakukan oleh engine lokal setiap sekitar 15 detik; **komputer dan engine harus tetap aktif**, koneksi internet diperlukan. Jadwal tidak didelegasikan ke penjadwal cloud platform. Proses/moderasi platform dapat menunda waktu tampil.
- Antrean tersimpan atomik di `data/publications/`. Jadwal pulih setelah restart. Jika sudah terlambat lebih dari 15 menit, posting ditahan untuk ditinjau; tidak langsung dikirim tanpa peninjauan.
- Antrean memiliki penguncian antarproses. Engine kedua yang memakai data yang sama ditolak, termasuk bila dibuka pada port berbeda.
- File yang dipreview dikunci dengan SHA-256 dan tidak mengikuti edit clip berikutnya. Perubahan/hilangnya file menghentikan pengiriman.
- Izin akun, durasi, interaksi, dan privasi diperiksa lagi saat pengiriman. Upload diproses satu per satu. TikTok dan YouTube dapat menolak posting karena kuota, moderasi, atau izin yang dicabut.
- Bila koneksi terputus setelah upload dimulai, aplikasi tidak memulai unggahan baru otomatis. Receipt YouTube/TikTok diperiksa untuk mengetahui hasilnya. Jika transfer belum lengkap/tidak ada receipt, periksa akun sebelum menyiapkan unggahan baru. Transfer yang terputus tidak dilanjutkan otomatis.
- “Mengunggah” dan “Diproses platform” berbeda dari status selesai. YouTube harus mengonfirmasi pemrosesan; TikTok harus mengembalikan `PUBLISH_COMPLETE`. Unggahan privat ditampilkan sebagai privat.

Token, client secret, dan URL sesi upload YouTube disimpan terpisah dalam `data/secrets/social.bin`, dienkripsi dengan **Windows DPAPI** pada Windows dan terikat pada pengguna Windows yang menyimpannya. Pada sistem non-Windows, file menggunakan permission `0600` (tidak dienkripsi). Kredensial tidak dikirim dalam respons UI atau log callback. Endpoint sosial dibatasi ke host dan origin workspace lokal; integrasi remote/multiuser belum disediakan. Simpan backup hanya di lokasi privat. **Putuskan** mencabut grant platform; jika pencabutan ditolak, koneksi tetap tampil supaya kegagalan terlihat.

## Status verifikasi

Kontrak API, OAuth/PKCE/state, penyimpanan kredensial Windows, caption/hashtag, izin, batas durasi, pemulihan antrean, pembatalan, dan pencegahan pengiriman ulang diuji dengan respons platform tiruan dan server HTTP lokal. Render MP4 watermark dan preview browser diuji dengan video lokal. Login, audit, upload, moderasi, kuota, dan penjadwalan ke akun platform nyata memerlukan kredensial serta izin akun dan belum diverifikasi di sesi ini.
