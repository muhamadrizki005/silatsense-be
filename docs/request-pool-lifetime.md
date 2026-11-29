# Request bersamaan dengan satu koneksi

Diagnosis 29 November 2026 dilakukan tanpa mengubah `.env.worker`, menaikkan jumlah koneksi, mengambil job asli, atau menghentikan API milik pengguna. API perbaikan dijalankan sementara pada port 8002 lalu dihentikan. API lama port 8001 tetap berjalan dan perlu direstart oleh penggunanya agar memuat perubahan.

## Bukti

Enam GET serentak ke API lama dengan Filess nyata menghasilkan 200 untuk auth/session dan dashboard, serta 500 untuk history, record-config, session/30, dan playback. Request gagal sekitar 5,03 detik, sama dengan batas tunggu pool. `SELECT 1` sukses tidak membuktikan pool proses API sedang tersedia: skrip diagnostik memakai Engine sendiri.

Reproduksi terisolasi memakai QueuePool ukuran 1, overflow 0, timeout 0,3 detik dan storage yang ditahan dengan event. Sebelum perbaikan, playback yang menunggu HEAD menahan koneksi sehingga lima GET lain gagal. Stack aman menunjukkan `database_pool_timeout` pada SQLAlchemy `impl.py:_do_get`. Setelah perbaikan kelima GET selesai selama storage masih ditahan, tanpa menambah koneksi. HEAD, pembukaan stream dan pembacaan chunk diuji terpisah.

Pada Filess nyata, source yang hanya memperbaiki B2 masih mengalami pool timeout 5 detik ketika beberapa request membaca database jarak jauh bersamaan. Logger baru mengonfirmasi `database_pool_timeout`; tidak ada error 1226 pada pengujian ini. Pemeriksaan provider hanya menampilkan satu query diagnostik atau satu koneksi Sleep tambahan, bukan bukti kuota lima koneksi habis.

Batas tunggu 30 detik dengan pool tetap 1/0 membuat dua putaran enam GET berhasil seluruhnya (200 untuk metadata, 206 untuk Range playback B2 sesi 30). Setelah pembacaan evaluasi diringankan, dua putaran berikutnya juga seluruhnya berhasil, dengan request terlama 16,963 dan 14,240 detik. Variasi urutan antrean dan latency jaringan berarti angka ini bukan SLA atau bukti kapasitas tanpa batas.

## Perbaikan

- Playback menyalin metadata scalar lalu rollback sebelum B2 HEAD/GET. Pemeriksaan akses baru per chunk/watchdog tetap berlaku dan menutup akses jika dicabut.
- Dashboard/history/status tidak lagi melakukan HEAD B2 per baris. Status media mencerminkan kelayakan berdasarkan metadata database; playback tetap mengecek keberadaan/ukuran objek dan otorisasi. Objek hilang atau ditolak tidak menghasilkan bytes yang tidak sah. Pemeriksaan file lokal tetap dipertahankan.
- Pembacaan history/status tidak membawa `result_json` pose besar. Statistik hanya membaca bagian model/analysis yang diperlukan, bukan seluruh timeline.
- Complete memisahkan HEAD dan copy objek dari transaksi. Versi sumber pertama disimpan pada JSON privat `DirectUpload.request_json._completionSource` di bawah lock pemilik. Retry atau copy bersamaan memakai versi yang sama. Setelah copy, authority/expiry dan respons sesi dibaca ulang di bawah lock sebelum pembuatan satu sesi/job. Tidak ada migrasi schema. JSON versi sumber harus tetap dipertahankan selama retry.
- Koneksi HTTP sudah dilepas sebelum analisis inline. Job claim/heartbeat/result memakai transaksi repository pendek; tidak ada perubahan lease/fencing worker.
- Batas tunggu queue pool default menjadi 30 detik. Ukuran pool tetap 1 dan overflow 0. Ini memberi waktu antre request remote, tidak menambah kapasitas database atau membatasi instance lain.
- Error HTTP mencatat kategori/kode DB dan lokasi stack dengan requestId. Pesan exception, SQL, parameter, token dan URL storage tidak dicatat. Middleware domain sebelumnya menelan exception menjadi 500 tanpa jejak penyebab.

## Menjalankan kembali

1. Hentikan API lokal melalui Ctrl+C pada terminal yang memilikinya. Jangan restart database atau membunuh koneksi provider.
2. Jika environment sudah mempunyai `DB_POOL_TIMEOUT_SECONDS=5`, ubah override itu menjadi `30`; bila tidak ada, default kode baru sudah 30. Pertahankan `DB_POOL_MODE=queue`, `DB_POOL_SIZE=1`, `DB_MAX_OVERFLOW=0`. `.env.worker` tidak diubah otomatis.
3. Jalankan API yang sama dengan satu worker: `python -m uvicorn app.main:app --env-file .env.worker --host 127.0.0.1 --port 8001 --workers 1`.
4. Ulangi dashboard/history/playback bersama. Cocokkan requestId FE dengan `http_request_failed` jika masih gagal. `database_capacity`/kode 1226 memerlukan pemeriksaan koneksi lintas proses/provider; `database_pool_timeout` menunjukkan antrean Engine proses tersebut. Jangan menyamakan keduanya.
5. Pastikan batas tunggu GET di FE tidak lebih pendek daripada antrean yang ingin ditoleransi; pengujian ini mencapai sekitar 17 detik. Untuk `/complete`, kebutuhan timeout 180 detik dari handoff inline tetap berlaku. Batas tunggu pool 30 detik tidak menjamin seluruh respons selesai dalam 30 detik.

Pengujian tidak menulis sesi 30/31 atau mengambil job dari Filess. Playback hanya memakai GET Range. Konfirmasi, copy gagal/retry, perubahan authVersion saat copy, konfirmasi tumpang tindih, dan analisis tertahan diuji dengan database/object store terisolasi. Tidak ada deploy atau aktivasi production pada perbaikan ini.

## Hasil pemeriksaan

- Suite native lengkap: 493 passed, 19 skipped (tes MySQL), 26 warnings dalam 65,96 detik. Tiga tes tambahan kemudian ditambahkan untuk retry copy, pencabutan akses saat copy, dan pembacaan metadata tanpa storage.
- Seluruh 13 tes lifetime request, termasuk tiga tambahan itu, lulus. Pemeriksaan gabungan pooling/status/lifetime terakhir: 26 passed.
- Suite MySQL 8.0 terisolasi: 100 passed dalam 213,23 detik, mencakup B2 upload, inline/konfirmasi bersamaan, lease/job, profil/statistik dan history/dashboard. Server uji pada port 33391 dihentikan normal setelah selesai; layanan database pengguna tidak direstart.
- Ruff fatal-error lint, format modul yang diperiksa, diff whitespace, dan pemeriksaan OpenAPI lulus. Warnings yang muncul berupa deprecation dependency test/config Alembic.
