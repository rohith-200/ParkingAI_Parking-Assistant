# Parking AI — Final (due Dec 1, 2026)

San Francisco parking assistant: **Can I park here?**, **nearby parking**, **capture a street spot**, **seller console**.
FastAPI + MySQL 8 backend, Expo React Native app, DataSF for city rules, Nebius Token Factory for VLM/LLM.

```
ParkingAI_Final/
├── docker-compose.yml           MySQL 8 (optional if you already have MySQL)
├── docker/mysql-init.sql        creates parking_test for integration tests
├── backend/
│   ├── app/
│   │   ├── main.py              FastAPI app, GET /health, starts the daily import
│   │   ├── config.py            settings from backend/.env
│   │   ├── database.py          SQLAlchemy engine/session
│   │   ├── scheduler.py         runs the DataSF import every day at 03:20 PT
│   │   ├── routers/admin.py     GET /admin/ingest/status, POST /admin/ingest
│   │   ├── ingest/
│   │   │   ├── schema.py        city_* tables + ingest_runs (MySQL DDL)
│   │   │   ├── transforms.py    DataSF row -> stored row (normalized days/times/geometry)
│   │   │   └── loader.py        fetch -> load into *_new -> check -> atomic swap -> log
│   │   └── services/
│   │       ├── datasf.py        paging client for the 4 DataSF datasets
│   │       ├── nebius.py        vlm_json() / llm_json() with JSON fallback
│   │       └── prompts.py       VLM + LLM prompts, schemas, Pydantic models
│   ├── scripts/
│   │   ├── explore_datasf.py    dataset exploration (counts, samples, value counts)
│   │   ├── ingest_datasf.py     run the import by hand / show status
│   │   └── smoke_nebius.py      Nebius smoke tests
│   └── tests/
│       ├── test_datasf_fields.py  TestDataSFFields: prints every DataSF field (opt-in, needs internet)
│       ├── test_transforms.py     offline
│       ├── test_ingest_mysql.py   full import into MySQL parking_test (opt-in)
│       └── test_setup.py          offline
└── mobile-starter/App.tsx       phone ↔ laptop + GPS check
```

**The app never reads data.sf.gov while serving drivers.** It reads the `city_*` tables in MySQL, which the import refreshes once a day.

## Today (Nov 23): setup, DataSF, Nebius

All commands run from `ParkingAI_Final/backend` unless noted. Windows: use `py` instead of `python3` and `.venv\Scripts\activate` instead of `source .venv/bin/activate`.

### 1. Python environment
```bash
cd ~/Desktop/ParkingAI_Final/backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # then edit .env
pytest -q                     # expect: 47 passed, 10 deselected (the opt-in network/DB tests)
```

### 2. MySQL
Either Docker (from `ParkingAI_Final/`):
```bash
docker compose up -d
```
or your existing MySQL 8:
```sql
CREATE DATABASE parking CHARACTER SET utf8mb4;
CREATE USER 'parking'@'localhost' IDENTIFIED BY 'parking';
GRANT ALL ON parking.* TO 'parking'@'localhost';
CREATE DATABASE parking_test CHARACTER SET utf8mb4;      -- for pytest -m mysql
GRANT ALL ON parking_test.* TO 'parking'@'localhost';
```
(Docker already created `parking_test` if this is a fresh volume. If you started the container before this file existed, run `docker compose down -v && docker compose up -d` once.)

### 3. Keys in `backend/.env`
- `NEBIUS_API_KEY`: Nebius Token Factory console → API keys.
- `DATASF_APP_TOKEN`: sign in at data.sf.gov → Developer settings → create app token (optional but avoids throttling).

### 4. Run the backend
```bash
python -m uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```
Open http://localhost:8000/health. You want `"database": {"ok": true}`, `"api_key_set": true`.

### 5. DataSF exploration
```bash
python -m scripts.explore_datasf
```
Check the SUMMARY says OK for all four datasets. Then open `data/samples/*_sample.json` and note:
- street sweeping: values of `weekday`, `fromhour`/`tohour`, and `week1`–`week5`
- meter policies: `scheduletype` values (seen: FREE, OP, PRE …) and the time format `9:00`
- regulations: list of `regulation` values (Time limited, No parking …)

Optional, ~2 minutes: `python -m scripts.explore_datasf --full` downloads all rows to `data/samples/<name>_all.json`.

### 5b. See every field of every dataset
```bash
pytest -m datasf -s                               # all 4 datasets
pytest -m datasf -s -k street_sweeping            # just one
```
`TestDataSFFields` prints, per dataset: field name, type, display name, how many of 200 rows have a value,
an example value and the official description. It also writes `data/samples/fields_<dataset>.md` (paste into
your report) and fails if a field our import needs has been renamed. Widen your terminal for the description column.

### 5c. Import DataSF into MySQL
```bash
python -m scripts.ingest_datasf               # all 4 datasets, ~1-3 minutes
python -m scripts.ingest_datasf --status      # rows loaded + last run per dataset
```
Want `success` on all 4 rows of the summary. The skip reasons column shows why rows were dropped
(e.g. `no_geometry`, `outside_sf_or_swapped`, `expired`). If data.sf.gov is slow or down, import from the
files you downloaded with `--full`: `python -m scripts.ingest_datasf --from-files data/samples`.

**Daily refresh:** while the server is running, the import runs by itself every day at 03:20 Pacific
(`INGEST_HOUR` / `INGEST_MINUTE` in `.env`), and immediately at startup if any city table is empty.
Each run loads into `<table>_new`, then swaps it in with one `RENAME TABLE`, so the app never sees half-loaded
data. If DataSF fails or returns under half the rows we already have, the old table stays and the error is written
to `ingest_runs`. Check it at http://localhost:8000/admin/ingest/status or trigger one with
`curl -X POST http://localhost:8000/admin/ingest`.

Stored tables (only the fields the rules need, plus the raw row as JSON for debugging):

| Table | From | Key fields stored |
| --- | --- | --- |
| `city_street_sweeping` | `yhqp-riqs` | cnn, corridor, limits, block_side, cnn_side, weekday_num (Mon=0), from_hour, to_hour, week1–week5, holidays, geom |
| `city_parking_meters` | `8vzz-qzz9` | post_id, street_name/num, blockface_id, cap_color, active_meter_flag, meter_type, location |
| `city_meter_policies` | `qq7v-hds4` | post_id, day_num, start_min, end_min (minutes after midnight), schedule_type, hourly_rate, time_limit_minutes |
| `city_parking_regulations` | `hi6h-neyh` | regulation, days, begin_min, end_min, hr_limit, rpp_area1–3, exceptions, geom |
| `ingest_runs` | — | one row per dataset per run: status, rows loaded/skipped, skip reasons, error |

Integration test of the whole import against MySQL (uses `parking_test`, never your real data):
```bash
pytest -m mysql -v       # expect 6 passed
```

### 6. Nebius smoke tests
```bash
python -m scripts.smoke_nebius --list                     # copy exact model ids into .env
python -m scripts.smoke_nebius                            # ping + LLM JSON + VLM on a synthetic image
python -m scripts.smoke_nebius --image ~/path/to/fall_photo1.jpg --image ~/path/to/fall_photo2.jpg
```
Want `ALL PASSED`. Note each step's latency and whether `json mode = json_schema` or `json_object`.

### 7. Phone check (from `ParkingAI_Final/`)
```bash
npx create-expo-app@latest mobile --template blank-typescript
cd mobile
npx expo install expo-location
cp ../mobile-starter/App.tsx ./App.tsx
npx expo start            # scan the QR code with Expo Go
```
Find your laptop's Wi-Fi IP (macOS: `ipconfig getifaddr en0`; Windows: `ipconfig` → IPv4) and type
`http://<that-ip>:8000` into the app. Tap **Ping /health** and **Read GPS**.
On campus Wi-Fi that blocks device-to-device traffic, use `npx expo start --tunnel` plus `ngrok http 8000` and paste the ngrok URL.

### Done for today when
- [ ] `pytest` 47 passed, and `pytest -m mysql` 6 passed
- [ ] `/health` shows database ok
- [ ] explore_datasf SUMMARY all OK; `pytest -m datasf -s` printed all fields
- [ ] `ingest_datasf` shows success for all 4 datasets
- [ ] smoke_nebius ALL PASSED on at least 3 real photos
- [ ] phone shows /health JSON and GPS coordinates

## DataSF facts (checked Nov 23, 2026)
| Dataset | ID | Rows | Notes |
| --- | --- | --- | --- |
| Street sweeping | `yhqp-riqs` | ~37.9k | `weekday`, `fromhour`, `tohour`, `week1`–`week5`, `holidays`, `cnnrightleft`, `blockside`, `line` |
| Parking meters | `8vzz-qzz9` | ~38.8k | location, cap color, active flag; **no hours or rates** |
| Meter policies | `qq7v-hds4` | ~15.9k | per-meter day/time windows, `scheduletype`, `hourlyrate`, `timelimitminutes`; join `postid` = `post_id` |
| Parking regulations | `hi6h-neyh` | ~7.8k | `regulation`, `days`, `hrs_begin`/`hrs_end`, `hrlimit`, `rpparea1`, `shape` |
| ~~Parking meters (old)~~ | `fqfu-vcqd` | — | returns empty records; not used |

`data.sfgov.org` now redirects to `data.sf.gov`; the code uses `data.sf.gov`.

## Phase 2 (Nov 26): "Can I park here?"

```
backend/app/
├── rules/
│   ├── calendar.py    SF time zone, SFMTA holidays (full/partial), week-of-month, days parser, "6:00 AM tomorrow (Wed)"
│   ├── context.py     nearest street + side (blockside / L-R), sweeping rows, regulations, nearest meter + schedules
│   └── engine.py      rules -> 7 days of time windows -> verdict, leave-by, pay, warnings, confidence (pure Python)
├── services/
│   ├── explain.py     facts -> Nebius LLM (strict JSON) -> headline; template if Nebius fails or contradicts the verdict
│   └── park_check.py  photo (optional) -> VLM -> rules -> explanation -> park_checks log
├── routers/park.py    POST /park/check, POST /park/check-photo, GET /park/rules
└── app_schema.py      park_checks table (created at startup)
```

### Try it
Start the server, open http://localhost:8000/docs, or use curl. Lombard St between Webster and Fillmore (north side), the block in test1.jpeg:

```bash
# now
curl -s -X POST localhost:8000/park/check -H 'content-type: application/json' \
  -d '{"lat":37.80004,"lng":-122.4352}' | python -m json.tool

# a chosen time (SF local): Tue Dec 1, 7 AM = 1st Tuesday street sweeping
curl -s -X POST localhost:8000/park/check -H 'content-type: application/json' \
  -d '{"lat":37.80004,"lng":-122.4352,"at":"2026-12-01T07:00:00"}' | python -m json.tool

# with your photo
curl -s -X POST localhost:8000/park/check-photo \
  -F lat=37.80004 -F lng=-122.4352 -F photo=@$HOME/Downloads/test1.jpeg | python -m json.tool

# what city data matched (street, side, sweeping rows, regulations, meter + schedule)
curl -s "localhost:8000/park/rules?lat=37.80004&lng=-122.4352" | python -m json.tool
```

Response: `verdict` (legal / legal_with_limits / illegal / unsure), `confidence`, `headline`, `explanation`, `tips`,
`leave_by_text`, `can_park_from_text`, `hourly_rate_text`, `pay_until_text`, `estimated_cost_text`, `warnings`,
the full `facts`, the VLM `photo` result, `explanation_source` (llm / template / template_after_llm_disagreed) and `timings_ms`.
Every check is stored in `park_checks` for the report.

### Rules implemented
| Source | Rule |
| --- | --- |
| Street sweeping | weekday + week-of-month flags + hours; holiday rows; FULL holidays off; PARTIAL holidays only night (12-6 AM) or `holidays=1` rows |
| Meters | cap Grey/Green: pay + limit; Yellow/Red: commercial only while running; Black/Brown/Purple: never for cars; status T: unsure; Port meters enforced on holidays |
| Meter schedules | TOW = no parking; ALT with rate = paid; ALT without rate = unsure; OP = paid + limit; PRE = free now, pay from next OP; FREE |
| Regulations | Time limited (RPP exempt, off on holidays); No parking any time / No Stopping / Limited No Parking / No overnight (always); Government permit; Pay or Permit; No oversized = warning |
| Photo (VLM) | red/blue painted curb (confidence >= 0.7) = no parking; yellow/white = unsure; green = short-limit warning; hydrant/driveway warnings; signs only confirm city data or add a warning |
| Time limits | counted per enforcement window (merged adjacent buckets); after the window ends the car may stay |

Tests: `pytest -q` (84 offline incl. 33 engine scenarios) and `pytest -m mysql -v` (17 incl. the API on real Lombard St rows).

## Backend v2 (Nov 27): the app's API

One `parking_slots` table holds every place: `street_parking_slot` (shared by drivers), `garage` and
`private_parking` (approved sellers). Photos live in `parking_slot_photos`. Times are SF local time.

### Tab 1: Find
| Method | Path | What |
| --- | --- | --- |
| GET | `/parking/search?lat&lng&start&end&types=street,garage,private&radius_m` | Now: street spots seen free in the last 20 min (still legal now) + places open with a free slot. Later: places only. Each item has `kind`, `distance_m`, `photo_url`, `available_text`; places add `quote`, `free_slots`. |
| GET | `/parking-slots/{id}` | Place details (photos, rules/instructions, hours, prices) or a street spot |
| GET | `/parking-slots/{id}/quote?start&end` | Free for that time? Price (full days x daily + remaining hours x hourly, capped at a day) |

### Tab 2: Can I park here?
`POST /park/check`, `POST /park/check-photo` (now include `disclaimer` + `street_only`), `GET /park/info` (disclaimer + curb color guide).

### Tab 3: Upload a street spot
| Method | Path | What |
| --- | --- | --- |
| POST | `/parking-slots/street/photo` | multipart `photo`, `lat`, `lng`, `analyze` (false = Enter details myself, true = Let AI analyze -> `ai` answers to review) |
| POST | `/parking-slots/street` | `photo_id` + answers: `cars_fit`, `curb_color` (grey = unpainted), `meter_seen`, `no_parking_zone` (yes/no/not_sure), `driveway`. Refused if no-parking zone, driveway, or illegal now. Stores `details_source` = user / ai / ai_edited. |
| POST | `/parking-slots/{id}/feedback` | `free` (seen free now) or `taken` |

### Bookings (garage / private)
| Method | Path | What |
| --- | --- | --- |
| POST | `/bookings` | `slot_id`, `start_time`, `end_time` (30 min to 7 days, up to 60 days ahead) |
| GET | `/bookings` | `{current, upcoming, past}`; each has `phase`, `can_cancel`, `can_change_start`, `can_change_end` |
| PATCH | `/bookings/{id}` | upcoming: start and/or end; current: end only |
| POST | `/bookings/{id}/cancel` | upcoming only (a booking in progress can't be cancelled) |

### Menu: profile, settings
`GET/PATCH /users/me` (name, phone, vehicle make/model/color/plate, seller_status),
`GET/POST /users/me/payment-methods`, `POST .../{id}/default`, `DELETE .../{id}` (brand + last 4 only), `GET /support`.

### Seller console
| Method | Path | What |
| --- | --- | --- |
| GET | `/seller/status` | none / pending / approved / rejected + message |
| POST | `/seller/applications` | multipart: contact_name, phone, email, business_name, business_type (garage, hotel, motel, restaurant, mall, office, residential, other + business_type_other), address, lat, lng, total_slots, description, rules_text, is_24h or open_time/close_time, open_days (0=Mon..6=Sun), price_per_hour, price_per_day, agreed, photos (1-6) |
| PUT | `/seller/applications/current` | edit + resubmit after a rejection |
| GET/PATCH | `/seller/place` | Location info tab + Rates tab (incl. `is_open` switch) |
| POST/DELETE | `/seller/place/photos[/{id}]` | add / remove photos |
| GET | `/seller/bookings?when=today/upcoming/current/past` | bookings at your place |
| POST | `/seller/bookings/{id}/arrived` | from 30 min before start |
| GET | `/seller/earnings?period=day/month` | last 30 days / 12 months + today, this month, all time, upcoming |

### Admin (you)
Put your account email in `.env`: `ADMIN_EMAILS=you@example.com` (restart the server). Then:
```bash
python -m scripts.admin_review                    # pending applications
python -m scripts.admin_review --approve 3
python -m scripts.admin_review --reject 3 --reason "Add a photo of the entrance"
```
or in Swagger: `GET /admin/applications`, `POST /admin/applications/{id}/approve|reject`. The DataSF import
endpoints (`/admin/ingest...`) are admin-only now too.

Tests: `pytest -q` (106 offline) and `pytest -m mysql -q` (29, incl. 12 end-to-end v2 flows).
