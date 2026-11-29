# Validasi MP4 terfragmentasi

Diagnosis lokal 29 November 2026 menemukan sesi 32 gagal `invalid_video` sebelum metadata width/height tersimpan. Objek B2 diunduh untuk diagnosis dengan verifikasi checksum, tanpa klaim job atau penulisan ulang sesi.

Video tersebut H.264 1280×720, 30 FPS. FFprobe membaca 108 paket/frame video dengan durasi track 3,6 detik; FFmpeg decode penuh dengan `-xerror` selesai exit 0. Container memiliki empat pasangan moof/mdat, termasuk track audio. OpenCV mengestimasi 111 frame dari durasi container sekitar 3,689 detik. Pemeriksaan lama `actual + 1 < FRAME_COUNT` salah menolak 108 frame yang lengkap.

`app/intelligence/video_container.py` membaca header box ISO BMFF dengan seek, tanpa memuat payload media atau menambah dependency native. Untuk fragmented MP4 satu track video, ia memilih track dari tkhd/hdlr dan menjumlahkan sample count trun pada traf/tfhd track itu. Sampel audio tidak dihitung. Dekode harus cocok dengan jumlah sample video tersebut. Box terpotong, tidak ada sampel video, dan beberapa track video tanpa kebijakan pemilihan eksplisit ditolak. Kebijakan count untuk MP4 biasa dan WebM tetap memakai pemeriksaan sebelumnya.

Aturan ini dipakai pada validasi `video_probe` serta ekstraksi temporal `movement_video`. Durasi untuk fragmented MP4 dihitung dari sample video/FPS, sementara seluruh frame tetap didekode dan diperiksa terhadap batas durasi/resolusi. Tidak ada perubahan model atau rubrik penilaian. FFmpeg CLI hanya dipakai saat diagnosis lokal, bukan dependency baru aplikasi/deployment.

Video sesi 32 yang sama kemudian lolos probe langsung dan subprocess terawasi. Analisis child terpisah selesai `reference_compared` dalam 2,65 detik, dengan 54 sampled frames dan 54 valid pose frames. Hasil diagnosis tidak ditulis ke database. Sesi 32 tetap failed sebagai catatan percobaan sebelumnya; setelah restart API lokal, unggah kembali untuk membuat percobaan baru melalui alur FE biasa.

Tes mencakup pemilihan track video/audio, beberapa fragmen, box terpotong, kurang frame hasil dekode, batas durasi, jalur validasi dan ekstraksi Coach. Video privat tidak dimasukkan ke Git; regresi file asli dijalankan hanya saat salinan diagnosis lokal tersedia.

Suite backend lengkap setelah perbaikan: 510 passed, 19 skipped (MySQL), 26 warnings dalam 73,06 detik. Ruff fatal-error lint, format dan pemeriksaan OpenAPI lulus. Tidak ada perubahan production atau penulisan ulang hasil sesi gagal.
