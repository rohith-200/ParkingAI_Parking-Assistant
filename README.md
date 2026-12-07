# Parking AI — Parking Assistant for San Francisco

Parking AI is an Android app that helps drivers in San Francisco **find a parking spot** and **know whether they can legally park there**. It combines the city's official parking data (DataSF), a rules engine, and hosted AI models that read photos of the curb and explain results in plain English.

Applied Research Project, MS Computer Science, San Francisco State University (December 2026).
Author: Rohith Gannoju · Advisor: Prof. Qun Wang

---

## The problem

Parking in San Francisco is two problems at once:

1. **Finding a spot.** Drivers circle the block looking for a gap. Spaces open and close within minutes, and parking apps mostly list paid garages, not free curb space.
2. **Knowing if it is legal.** One curb can depend on seven things: curb color, posted signs, meter hours, street sweeping, time limits, holidays, and even which side of the street you are on. Almost all of this is published on DataSF, but nobody can query it while standing at the curb.

## What the app does

| Tab | Question it answers |
| --- | --- |
| **Find** | Where can I park, now or later? Shows street spots shared by other drivers in the last 20 minutes, garages and private places with price and free spaces, as a list and on a map. |
| **Can I park?** | Can I park here, and until when? Gives one verdict (legal, legal with limits, illegal, unsure), the time to move the car, payment and rate, the next street sweeping, and every city rule for that curb. |
| **Upload** | I'm leaving — share this spot. The driver takes a photo, the AI fills in the details (number of spaces, curb color of each space, meter, signs), the driver checks every answer and shares it. |
| **Seller console** | Garages, hotels, restaurants and homes apply to rent their spaces. After admin approval they manage location, rates, earnings and bookings. |
| **Train** (admin only) | Label street photos, score the AI on 14 detection questions and teach it with written lessons. |

---

## Design

### Core idea

> **City data decides the rules. The model only describes the photo. Code checks both, and the driver has the final word.**

The AI never decides whether parking is legal. Legal answers come from a deterministic rules engine over official data, so they are repeatable and testable. The vision model returns a strict JSON description of the photo, code applies guardrails to it, and the user confirms before anything is saved.

### Architecture

```mermaid
flowchart TB
    app["Android app<br/>React Native + Expo SDK 58<br/>Find · Can I park? · Upload · Menu · Seller · Train"]
    subgraph backend["FastAPI backend (Python)"]
        direction LR
        auth["Login<br/>bcrypt + JWT"]
        rules["Rules engine<br/>verdicts"]
        search["Search and<br/>bookings"]
        spots["Spot sharing<br/>meters"]
        seller["Seller console<br/>admin approval"]
        trainer["Trainer<br/>score, lessons"]
        sched["Nightly import<br/>3:20 AM"]
        ai["AI helpers<br/>fallbacks"]
    end
    subgraph storage["Storage"]
        city[("MySQL 8<br/>city tables")]
        appdb[("MySQL 8<br/>app tables")]
        files["uploads/<br/>photos"]
    end
    datasf["DataSF (data.sf.gov)<br/>4 datasets"]
    subgraph nebius["Nebius Token Factory"]
        vlm["Gemma 3 27B<br/>photo → JSON"]
        llm["Qwen3-30B-A3B / gpt-oss-120b<br/>facts → plain words"]
    end

    app <-->|REST + JSON, JWT| backend
    backend <-->|SQLAlchemy| storage
    datasf -->|copied nightly| sched
    ai <--> vlm
    ai <--> llm
```

- The app talks **only** to the backend. API keys never leave the server.
- City data is **copied into MySQL every night**, so answers are fast and still work when DataSF is slow.
- Photos are stored on disk; only their paths are stored in MySQL.
- All model calls go through one client with a **fallback list**, a timeout and a template answer if every model fails.

### Tech stack

| Layer | Technology |
| --- | --- |
| Mobile app | React Native, Expo SDK 58, TypeScript, React Navigation, Zustand, TanStack React Query, Axios, React Native Paper, react-native-maps |
| Backend | Python, FastAPI, Pydantic, SQLAlchemy, APScheduler, bcrypt, JWT (HS256) |
| Database | MySQL 8 with spatial indexes (R-tree) |
| City data | DataSF Socrata API: street sweeping, parking meters, meter schedules and rates, parking regulations |
| AI | Nebius Token Factory (OpenAI-compatible API): Gemma 3 27B (vision), Qwen3-30B-A3B and gpt-oss-120b (text) |

### Nightly city-data import

1. Download every page of 4 DataSF datasets (sweeping `yhqp-riqs`, meters `8vzz-qzz9`, meter schedules `qq7v-hds4`, regulations `hi6h-neyh`).
2. Clean the rows (days, times, geometry inside San Francisco).
3. Load into a new copy of each table.
4. Check that the new copy has at least 50% of the old row count; otherwise keep the old table.
5. Swap tables in one `RENAME TABLE` step, so the app never reads a half-loaded table.

Runs at 3:20 AM Pacific inside the API process, and catches up at startup if the data is more than a day old.

### Rules engine ("Can I park?")

1. Find the nearest street segment and the curb line on the driver's side (DataSF draws a separate line for each curb).
2. Collect the rules for that curb: sweeping schedules, nearby regulations, the closest meter on the same side and its weekly schedule, and SFMTA holidays.
3. Build time windows for the next 7 days (no parking, paid, time limit).
4. Return a verdict — **legal, legal with limits, illegal or unsure** — plus the leave-by time, the next time parking is allowed, payment, rate and time limit.

An LLM turns the decided facts into a short headline. If it fails or contradicts the verdict, a template is used.

### Reading a curb photo

- **Gemma 3 27B** returns JSON that follows a strict schema (constrained decoding), at temperature 0.
- **Prompt v3** asks the model to describe every gap along the curb (its length compared with a car, what blocks it, the curb paint and the evidence for it). **Code decides** which gaps are real spaces.
- **Guardrails:** a gap shorter than a car, a driveway, a red curb or a hidden curb never counts as a space; a stencil such as "TOW AWAY" on a curb called unpainted sets the color to unknown; confidence is capped when the answer contradicts itself.
- **Lessons** written in the Train tab (up to 15) are added to the prompt for every photo analysis. This is in-context learning, not fine-tuning.

### Finding nearby parking

A filter-and-refine spatial query: a bounding box on MySQL's R-tree spatial index, then the exact distance with `ST_Distance_Sphere`. Street spots must be fresh (last 20 minutes) and legal right now; garages and private places must be open and have a free space for the whole requested time. Results are ranked by distance, plus 20 m per minute since a street spot was shared.

### Bookings

Availability is time-based: free spaces = total spaces − bookings that overlap the requested time. A database row lock prevents two drivers from booking the last space at the same moment. Price = full days × daily rate + remaining hours × hourly rate (never more than one extra day).

### Results

- **157 automated backend tests** (116 offline, 37 against a MySQL test database, 4 against the live DataSF API).
- **Train tab score with prompt v3: 86%** on 11 labeled street photos. Counting empty spaces and the color of each space are the weakest questions (36%).

---

## Project structure

```
ParkingAI_Final/
├── backend/
│   ├── app/
│   │   ├── routers/      HTTP endpoints (auth, park, places, seller, admin, trainer)
│   │   ├── services/     business logic, Nebius client, prompts, search, bookings, training
│   │   ├── rules/        rules engine, curb and meter lookup, holidays
│   │   ├── ingest/       DataSF import and table swap
│   │   ├── config.py     settings read from .env
│   │   ├── scheduler.py  nightly import
│   │   └── main.py       FastAPI app
│   ├── scripts/          ingest, seed demo data, admin review, Nebius smoke test
│   ├── tests/            pytest suites
│   ├── requirements.txt
│   └── .env.example
├── mobile/               Expo / React Native app
├── docker/               MySQL init script
└── docker-compose.yml    local MySQL 8
```

---

## Running it locally

### Requirements

- Python 3.11 or newer
- MySQL 8 (or Docker, to run it with `docker compose`)
- Node.js 20 or newer, and the **Expo Go** app on an Android phone
- A Nebius Token Factory API key
- Optional: a DataSF app token

### 1. Database

```bash
docker compose up -d
```

This starts MySQL 8 with a `parking` database and user, plus a separate `parking_test` database for tests. If you use your own MySQL install instead, create the database and user yourself and update `DATABASE_URL`.

### 2. Backend

```bash
cd backend
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env               # then fill in the values (see below)

python -m scripts.ingest_datasf    # first import of the 4 city datasets
python -m scripts.seed_demo        # optional demo places and a driver account
python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Check it at `http://localhost:8000/health` and the API docs at `http://localhost:8000/docs`.

### 3. Mobile app

```bash
cd mobile
npm install
cp .env.example .env               # set EXPO_PUBLIC_API_URL to your laptop's IP
npx expo start
```

Scan the QR code with Expo Go. The phone and laptop must be on the same Wi-Fi. On networks that block device-to-device traffic (many campus networks), use a phone hotspot, or `npx expo start --tunnel` plus a tunnel to port 8000. The server address can also be changed in the app: tap **Server** on the Login screen or in Settings.

### 4. Tests

```bash
cd backend
pytest                 # offline tests
pytest -m mysql        # needs MySQL running (uses the parking_test database)
pytest -m datasf -s    # calls the live DataSF API
```

---

## Environment variables

### `backend/.env`

Copy `backend/.env.example` to `backend/.env`. **Never commit `.env`** — it is listed in `.gitignore`.

| Variable | Required | Example / default | What it is |
| --- | --- | --- | --- |
| `DATABASE_URL` | Yes | `mysql+pymysql://parking:parking@127.0.0.1:3306/parking` | MySQL connection string |
| `NEBIUS_API_KEY` | Yes | — | API key from Nebius Token Factory |
| `NEBIUS_BASE_URL` | No | `https://api.tokenfactory.nebius.com/v1/` | OpenAI-compatible endpoint |
| `NEBIUS_VLM_MODEL` | No | `google/gemma-3-27b-it` | Vision model for curb photos |
| `NEBIUS_VLM_FALLBACK_MODELS` | No | *(empty)* | Comma-separated backup vision models |
| `NEBIUS_LLM_MODEL` | No | `Qwen/Qwen3-30B-A3B-Instruct-2507` | Text model for explanations |
| `NEBIUS_LLM_FALLBACK_MODELS` | No | `openai/gpt-oss-120b` | Comma-separated backup text models |
| `NEBIUS_TIMEOUT_SECONDS` | No | `30` | Timeout per model call |
| `JWT_SECRET` | Yes | a long random string | Signs login tokens. Generate one with `python -c "import secrets; print(secrets.token_urlsafe(48))"` |
| `JWT_EXPIRE_MINUTES` | No | `10080` (7 days) | How long a login lasts |
| `ADMIN_EMAILS` | Yes | `you@example.com` | Comma-separated emails that can approve sellers and see the Train tab |
| `DATASF_APP_TOKEN` | Recommended | — | DataSF app token (data.sf.gov → Developer Settings); avoids throttling |
| `TIMEZONE` | No | `America/Los_Angeles` | Time zone for rules and schedules |
| `UPLOAD_DIR` | No | `uploads` | Folder for photos |
| `STREET_WINDOW_MINUTES` | No | `20` | How long a shared street spot stays visible |
| `ENABLE_SCHEDULER` | No | `true` | Run the nightly DataSF import inside the API |
| `INGEST_HOUR` / `INGEST_MINUTE` | No | `3` / `20` | Time of the nightly import |
| `INGEST_ON_STARTUP_IF_EMPTY` | No | `true` | Import at startup if the city tables are empty or out of date |
| `TEST_DATABASE_URL` | No | `..._test` database | Database used by `pytest -m mysql` |

Use `python -m scripts.smoke_nebius --list` to see the exact model IDs your Nebius account can use, and `python -m scripts.smoke_nebius` to test the key and models.

### `mobile/.env`

| Variable | Example | What it is |
| --- | --- | --- |
| `EXPO_PUBLIC_API_URL` | `http://192.168.1.23:8000` | Backend address the app starts with. Use the laptop's Wi-Fi IP, not `localhost`. It can be changed later in the app. |

---

## Future scope

- **Live footage:** use street cameras and drivers' dash cams to show which curbs are free right now, with faces and plates blurred on the server.
- **Calendar and Gmail:** with the user's permission, find the venue and time of an upcoming event or booking email and reserve a nearby space ahead of time, with a leave-by reminder.
- **My Car:** tickets, insurance, license and registration in one place, with due-date reminders and safety recall alerts (NHTSA's public API).
- **Better detection:** re-test with the written lessons, collect a few hundred labeled photos through the Train tab and shared spots, and fine-tune an open vision model.
- **Payments:** Stripe payments and payouts to sellers.
- **Cloud deployment:** cloud server, cloud photo storage and HTTPS, so the app works outside the local network. The backend's OpenAI-compatible client can also move to another provider, such as AWS Bedrock, by changing the base URL, key and model names.
- **iOS release:** the app is already cross-platform.
- **More city data:** temporary no-parking permits for events and construction.

---

## Acknowledgements

Thanks to Prof. Qun Wang for guidance throughout this project, San Francisco State University for GPU time in the first phase, and the City and County of San Francisco and SFMTA for publishing the open data this project depends on.
