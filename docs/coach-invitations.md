# Undangan Member–Coach melalui website

Status: BE siap untuk integrasi FE; belum dirilis. Memerlukan migrasi `0009`. Semua endpoint memakai bearer token dan `Cache-Control: no-store`; POST mengikuti pemeriksaan Origin existing. Tidak ada email, perubahan role, atau perpindahan Coach otomatis.

Kode dapat dipakai beberapa Member sampai kedaluwarsa/dicabut. Masa berlaku default 7 hari, pilihan 1–30 hari. Maksimal 5 undangan belum dicabut/belum kedaluwarsa per Coach. Member wajib login. Panggil preview saat pengguna meminta pemeriksaan, bukan pada setiap penekanan tombol.

## Kontrak FE

| Method / path | Input | Respons |
| --- | --- | --- |
| POST `/api/v1/coach/invitations` | `{ "expiresInDays": 7 }`, header `Idempotency-Key` | 201 `InvitationOut` |
| GET `/api/v1/coach/invitations` | `limit` 1–100 (default 20), `cursor` opsional | 200 `{items,nextCursor}` |
| POST `/api/v1/coach/invitations/{id}/revoke` | tanpa body | 200 `InvitationOut`, aman diulang |
| POST `/api/v1/member/coach-invitations/preview` | `{ "code": "ABCD-EFGH-IJKL-MNOP" }` | 200 `InvitationPreview` |
| POST `/api/v1/member/coach-invitations/accept` | body kode, header `Idempotency-Key` | 200 `InvitationJoined` |

Contoh berikut ilustratif, bukan kode aktif. Huruf kecil, spasi dan tanda hubung diterima; bentuk kanonis berisi 16 karakter Base32 (A–Z, 2–7). Jangan menaruh kode di URL/query, analytics atau log.

Coach membuat/melihat kode:

```json
{
  "id": "12",
  "code": "ABCD-EFGH-IJKL-MNOP",
  "status": "active",
  "createdAt": "2026-11-29T10:00:00Z",
  "expiresAt": "2026-12-06T10:00:00Z",
  "revokedAt": null
}
```

Status Coach: `active`, `expired`, `revoked`, `invalidated`. Setelah pencabutan, `revokedAt` terisi. Pencabutan tidak melepaskan Member yang sudah bergabung. List memakai cursor bertanda tangan yang terikat pada Coach dan nilai limit.

Member memeriksa nama Coach sebelum mengonfirmasi:

```json
{
  "invitationId": "12",
  "coach": { "id": "16", "fullName": "Coach", "title": null },
  "expiresAt": "2026-12-06T10:00:00Z",
  "canJoin": true,
  "reason": null,
  "transferRequired": false
}
```

Jika sudah memiliki Coach, preview tetap menampilkan nama tujuan dengan `canJoin: false`, `reason: "coach_already_assigned"`, `transferRequired: true`. Tampilkan proses pindah terpisah/hubungi pengelola. Ini berlaku juga jika kode milik Coach yang sama. Preview hanya informasi sementara; accept memeriksa lagi expiry, revocation dan assignment.

Konfirmasi bergabung:

```json
{
  "invitationId": "12",
  "assignmentEventId": "25",
  "coach": { "id": "16", "fullName": "Coach", "title": null },
  "joinedAt": "2026-11-29T10:02:00Z"
}
```

Setelah 200, muat ulang profil/dashboard Member dan roster Coach. Akses hasil mengikuti assignment existing. FE tidak membuat relasi tambahan.

## Retry, histori dan race

Simpan satu key acak untuk satu aksi konfirmasi. Jika jaringan putus, kirim lagi kode/key yang sama. Kapitalisasi, spasi dan tanda hubung tidak mengubah fingerprint. Replay mengembalikan respons awal tanpa assignment/event baru, termasuk setelah kode dicabut/kedaluwarsa, selama assignment/event masih aktif. Setelah transfer/unassign, replay menghasilkan `assignment_changed` dan tidak mengembalikan Coach lama.

Key sama untuk kode berbeda menghasilkan `idempotency_conflict`. Key baru saat sudah punya Coach menghasilkan `coach_already_assigned`. Create juga memerlukan key; replay menampilkan keadaan terkini dari undangan yang sama tanpa memperpanjang masa berlaku atau mengaktifkannya ulang.

Lock Member yang sama dengan `assign_coach` menjadi gerbang serialisasi. Urutan lock accept adalah Member, Coach, lalu undangan; revoke memakai Coach lalu undangan. Urutan ini memperhitungkan lock foreign key saat menulis assignment/receipt agar tidak membentuk siklus dengan revoke. Jika accept menang, Member bergabung dan revoke mencegah penerimaan berikutnya. Jika revoke menang, accept ditolak. Assignment, `AssignmentEvent` existing dan receipt commit atomik. Actor histori `member:<id>`, reason `website-invitation:<id>`; tidak ada kode mentah di histori. Primary key assignment Member tetap menjamin satu Coach aktif.

## Error integrasi

Format domain existing, contoh:

```json
{
  "code": "coach_already_assigned",
  "detail": "Member sudah memiliki Coach. Gunakan proses pindah Coach terpisah.",
  "requestId": "request-id-dari-server"
}
```

| HTTP | Code | Tindakan FE |
| --- | --- | --- |
| 401 | `unauthenticated` | Login/refresh sesuai alur auth existing |
| 403 | `forbidden_role` | Tampilkan fitur sesuai role |
| 403 | `origin_not_allowed` | Periksa origin deployment FE |
| 404 | `not_found` | Undangan revoke tidak ada/bukan milik Coach |
| 409 | `coach_already_assigned` | Arahkan ke proses pindah terpisah |
| 409 | `idempotency_conflict` | Key digunakan untuk payload/kode lain; jangan retry otomatis |
| 409 | `assignment_changed` | Muat ulang profil; jangan restore assignment lama |
| 422 | `invalid_invitation` | Kode salah/malformed/expired/revoked/invalidated atau tujuan bukan Coach; tampilkan pesan umum |
| 422 | `validation_error` | Body/header/batas hari tidak valid |
| 422 | `invalid_cursor` | Mulai dari halaman pertama |
| 429 | `rate_limited` | Hentikan retry otomatis; tunggu jendela berikutnya |
| 429 | `invitation_quota_exceeded` | Cabut kode aktif sebelum membuat yang baru |
| 500 | `internal_error` | Simpan requestId; retry konfirmasi dengan key awal bila perlu |

Budget preview+accept dibagi bersama: 10 percobaan per Member dan 60 per IP dalam jendela UTC tetap 15 menit, termasuk kode gagal/replay. Create dibatasi 20 per Coach per jendela UTC harian. Counter memakai bucket existing tanpa menyimpan kode/IP mentah. Pengguna di balik satu server FE/NAT dapat berbagi limit IP; sesuaikan melalui konfigurasi. Tidak ada penguncian global kode yang dapat dipakai penyerang untuk mematikan undangan Coach.

## Konfigurasi dan rilis

```dotenv
INVITATION_MEMBER_ATTEMPTS_PER_15_MINUTES=10
INVITATION_IP_ATTEMPTS_PER_15_MINUTES=60
INVITATION_CREATES_PER_DAY=20
INVITATION_MAX_ACTIVE=5
```

Kode 80-bit diturunkan dengan HMAC dan domain khusus dari JWT_SECRET serta nonce acak. Database menyimpan nonce/hash; list merekonstruksi kode milik Coach tanpa menyimpan teks mentah. Rotasi JWT_SECRET membatalkan kode lama: list menjadi `invalidated` dengan `code: null`, accept baru ditolak. Coach mencabut kode lama untuk membebaskan kuota lalu membuat yang baru. Assignment existing tidak berubah. Replay receipt tetap memerlukan autentikasi baru dan assignment/event yang sama.

Setelah koordinasi FE: backup database, uji `alembic upgrade head` dan `alembic check` di development/Preview terisolasi, sepakati UI/kontrak, lalu migrasi production ke `0009` dan deploy paket BE privat terbaru. Tidak ada migrasi production pada implementasi ini. Readiness API/worker source baru memerlukan `0009`; source lama hanya menerima `0008`, sehingga jadwal migrasi/deployment perlu diselaraskan.

Rollback paling aman mempertahankan tabel baru dan menonaktifkan UI undangan sambil memperbaiki handler. Downgrade `0008` menghapus undangan/receipt dan membutuhkan persetujuan karena replay hilang; assignment/histori existing tidak dihapus. Selaraskan readiness saat rollback. Jangan menghapus assignment murid untuk membatalkan kode undangan.

## Verifikasi

Tes mencakup alur create/list/revoke/preview/accept, roster/profil existing, isolasi pemilik/role/Origin, expiry, normalisasi kode, quota/rate limit, retry setelah revoke/transfer, rollback transaksi ketika receipt gagal, serta pencabutan autentikasi saat request berlangsung. MySQL terisolasi memeriksa dua accept bersamaan (kode/key sama maupun Coach berbeda), kedua urutan race revoke/accept, migrasi `0009`, `alembic check`, dan pelestarian assignment/histori saat downgrade. Semua pengujian memakai database/object terisolasi; tidak ada kode undangan atau assignment tes yang dibuat pada Filess production.
