# Rilis analisis inline pada konfirmasi B2

Mode ini memproses job sesi terkait di dalam request `/api/v1/member/uploads/{uploadId}/complete`. Default `UPLOAD_ANALYSIS_EXECUTION=queued`. Aktivasi production menunggu koordinasi agent FE. Kontrak HTTP tetap 202 dengan `sessionId`, `uploadedAt`, `statusUrl`, dan `evaluationUrl`.

## Perilaku dan recovery

Konfirmasi existing memakai lock pemilik dan menyimpan respons sesi secara atomik. Setelah commit, Session HTTP ditutup sebelum download dan inference. Inline memakai `Worker.run_once(session_id=...)` sehingga tidak mengambil job sesi lain. Semua klaim tetap mengikuti lease, batas attempt, heartbeat, dan token fencing existing.

Konfirmasi bersamaan atau ulang mengembalikan sesi yang sama. Lease aktif menahan klaim kedua. Bila invocation berhenti, konfirmasi berikutnya setelah lease kedaluwarsa mengambil ulang job sesi tersebut. GET status saja tidak memulai ulang analisis. Commit dari claim lama ditolak. Tidak ada fault injection, endpoint debug, atau kunci eksperimen di source rilis.

Budget inline default 240 detik mencakup download/probe/inference pada titik pemeriksaan dan batas subprocess. Probe tetap memakai timeout terpisah. Operasi I/O yang sedang memblokir dapat melampaui titik pemeriksaan sampai timeout jaringan. Platform menghentikan function pada 300 detik. Jika deadline inline habis, job dapat masuk antrean retry sesuai batas attempt. FE harus mengulangi complete dengan backoff untuk memulihkannya. Status terminal failed mengikuti kontrak error existing.

## Dependency dan library native

Generator `scripts.prepare_inline_release` membuat snapshot Linux x86_64/Python 3.12 baru di bawah `.cache`. Output tidak boleh sudah ada. Tidak ada file `.env`, Git metadata, dataset, atau kredensial yang disalin.

Input diambil dari `requirements-lock.txt`. MediaPipe 0.10.35 dan OpenCV contrib 4.14.0.94 dipin. Generator mengunduh wheel Linux MediaPipe resmi dan memverifikasi SHA-256 yang tersimpan di source. Ia mengganti satu baris dependency metadata dari OpenCV GUI menjadi contrib headless, memperbarui RECORD, dan membuat wheel deterministik. Binary MediaPipe identik. Ini wheel kompatibilitas khusus, bukan wheel headless resmi MediaPipe. Tidak memasang dua distribusi cv2 bersamaan.

Alias versi ekstraksi mengenali tepat satu provider OpenCV contrib. Versi numeriknya tetap dibandingkan dengan signature artifact Coach. Model pose dan Coach harus mempunyai checksum input yang sesuai, dan signature Coach harus cocok dengan pose serta versi dependency pada release lock. Model tidak dimodifikasi.

GLES/EGL berasal dari paket Ubuntu libegl1, libgles2 dan libglvnd0 versi 1.4.0-1 yang hash-nya dipin. Generator mengekstrak hanya library yang ditentukan dan copyright package tanpa mengekstrak path arsip ke filesystem. Library disertakan dalam `runtime_assets` dan diakses child melalui `NATIVE_LIBRARY_ROOT`/`LD_LIBRARY_PATH`. Pemilihan versi ini menghindari kebutuhan GLIBC_2.38 dari library Ubuntu desktop yang sempat gagal di Vercel.

Manifest output mencatat hash wheel upstream, wheel hasil perubahan, paket native, dan kedua model. Perubahan versi atau hash harus direview dan diuji ulang. Installer otomatis Vercel harus digunakan agar optimasi bundle berjalan. Custom install command pada eksperimen sebelumnya terkena batas 225 MB.

## Membuat paket

Jalankan dari root backend dengan dependency development terpasang. `zstandard` hanya dipakai generator untuk membaca paket Debian dan tidak masuk dependency inference.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m scripts.prepare_inline_release --output .cache/inline-release-01 --pose-model artifacts/pose/pose_landmarker_lite.task --pose-sha256 <SHA256_POSE> --coach-model <PATH_MODEL_COACH> --coach-sha256 <SHA256_COACH>
```

Perintah menolak checksum yang berbeda. Gunakan hash yang disetujui untuk model yang akan dirilis. Simpan output dan manifest sebagai artifact privat. Jangan menambahkan snapshot ke Git.

## Konfigurasi Preview dan koordinasi FE

Konfigurasikan DATABASE_URL, B2 credentials/bucket/region/endpoint, JWT_SECRET, FRONTEND_ORIGIN dan cookie pada environment Preview yang sesuai. Gunakan akun uji khusus. Tidak menyalin nilai tersebut ke dokumentasi atau source. Konfigurasi model otomatis dihasilkan bersama snapshot.

| Setting | Nilai |
| --- | --- |
| UPLOAD_ANALYSIS_EXECUTION | queued secara default, inline hanya pada target yang diaktifkan |
| ANALYSIS_MODE | coach-reference untuk pipeline Coach |
| STORAGE_ADAPTER | b2 |
| POSE_MODEL_PATH | runtime_assets/pose.task |
| COACH_REFERENCE_MODEL_PATH | runtime_assets/coach.json |
| NATIVE_LIBRARY_ROOT | runtime_assets |
| INLINE_ANALYSIS_TIMEOUT_SECONDS | 240 |
| maxDuration function | 300 detik |
| memory function | 2048 MB |
| DB_POOL_SIZE / DB_MAX_OVERFLOW | 1 / 0 bila queue pool dipakai |

Model checksum dihasilkan generator. `DB_POOL_MODE=null` dapat mengurangi koneksi idle pada serverless, tetapi tidak membatasi concurrency lintas instance. Anggaran akun Filess lima koneksi tetap berlaku.

```powershell
npx vercel deploy .cache/inline-release-01 --project silatsense-be --environment preview --env UPLOAD_ANALYSIS_EXECUTION=inline
```

Verifikasi model dan dependency dapat dilakukan offline di lingkungan paket dengan `python -m scripts.verify_coach_model --model runtime_assets/coach.json --sha256 <SHA256_COACH> --pose-model runtime_assets/pose.task`. Untuk menjalankan native pada Linux, set LD_LIBRARY_PATH ke absolute path runtime_assets sebelum menjalankan interpreter. Child aplikasi mengaturnya melalui NATIVE_LIBRARY_ROOT.

Agent FE perlu meningkatkan timeout complete dari 20 menjadi 180 detik untuk validasi lanjutan, memeriksa batas proxy, menyimpan uploadId untuk retry, dan membaca status/evaluation setelah 202. Jika request putus, gunakan uploadId sama. Processing yang tertinggal membutuhkan complete ulang setelah lease berakhir. Jangan membuat upload baru otomatis atau retry tanpa batas setelah failed.

Setelah FE menyetujui kontrak/timeout, pengelola dapat mendeploy artifact yang sama ke production dengan override inline. Perubahan source ini tidak mengaktifkan flag tersebut otomatis. Jangan memakai root checkout biasa untuk aktivasi native karena model privat tidak menjadi input deploy root.

## Rollback

1. Kembalikan flag execution ke queued pada deployment pengganti atau gunakan deployment sebelumnya yang diketahui bekerja. Lakukan lewat konfigurasi/deployment target, bukan perubahan job atau reset token.
2. Hentikan pengiriman upload baru sementara bila tidak tersedia worker untuk mode queued. Mode queued memerlukan consumer untuk memproses job.
3. Job yang sedang processing tetap mempunyai lease. Biarkan lease berakhir sebelum diambil oleh worker atau deployment inline yang pulih. Jangan menghapus sesi atau membuat job pengganti untuk retry konfirmasi.
4. Untuk memperbaiki runtime native, kembali ke artifact terverifikasi beserta manifest/model yang sama. Pertahankan uploadId agar sesi lama dapat dipulihkan.

Tidak ada migrasi database untuk fitur ini. Rollback tidak memerlukan downgrade schema. Hindari menjalankan beberapa deployment yang memakai checksum atau pilihan analyzer berbeda untuk upload yang sedang berlangsung; snapshot konfigurasi job tetap menjadi acuan.

Perbaikan lifetime koneksi menyimpan `_completionSource` di JSON privat reservasi upload agar copy/retry memakai versi B2 yang sama. Untuk rollback mode, gunakan `queued` pada source terbaru sehingga aturan pinning tetap berjalan. Bila harus kembali ke source lama yang belum memahami pinning, hentikan konfirmasi upload yang belum selesai sampai handler terbaru tersedia kembali. Jangan menghapus penanda versi atau menggantinya dengan HEAD objek staging terbaru. Lihat [diagnosis dan pemulihan pool](request-pool-lifetime.md) serta [validasi fragmented MP4](video-validation.md).

## Bukti dan keterbatasan

Eksperimen Preview sebelumnya memakai B2 nyata dan Filess. Video pendek membalas dalam 17,78 detik, cold-start complete 36,63 detik, dan video 59 detik/sekitar 96 MB dalam 80,77 detik. Puncak invocation yang tercatat 1017 MB dari alokasi 2048 MB. Dua complete simultan menghasilkan satu sesi/job/hasil. Client disconnect dua detik dan invocation yang dihentikan sesudah claim berhasil pulih. Seluruh tujuh sesi uji masing-masing mempunyai satu hasil. Fault injection dilakukan sebelum inference, belum pada setiap tahapan commit/download.

Sampel panjang berupa demonstrasi yang diulang dan di-encode ulang pada 1080p. Angka ini bukan SLA atau bukti kapasitas multi-user/4K. Pemantauan produksi perlu memperhatikan latency B2/database, batas koneksi Filess dan durasi/memori invocation.

Pemeriksaan source rilis mencakup klaim per sesi, duplicate replay, lease aktif/expired, stale fencing, deadline retry, determinisme wheel dan penolakan checksum. Hasil tes aktual dan verifikasi paket dicatat dalam PR. Model dan data pengujian privat tidak disertakan di repository.

Verifikasi ulang paket yang dibuat generator pada 29 November 2026: Preview `silatsense-jzbuqxgj5-blekcats-projects.vercel.app` memproses video pendek dari B2 dalam 16,89 detik sampai respons complete 202; status berikutnya `completed` dan evaluasi `reference_compared`. Suite native lulus 483 tes (19 tes MySQL dilewati), lalu 19 tes pada MySQL terisolasi lulus, termasuk konfirmasi bersamaan. Pemeriksaan tambahan verifier/model/API lulus 19 tes. Format, lint error fatal, dan ekspor OpenAPI diperiksa tanpa perubahan kontrak HTTP.
