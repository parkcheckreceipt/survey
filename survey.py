import base64
import io
import json
import os
import random
import sqlite3
import string
import time
from contextlib import contextmanager

import pandas as pd
import qrcode
import streamlit as st
from openpyxl.worksheet.datavalidation import DataValidation
from PIL import Image

st.set_page_config(page_title="Live-Umfrage & Quiz", page_icon="📊", layout="wide")
DB_FILE = "umfrage_daten.db"
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

@st.cache_data
def load_logo_b64():
    for fname in ["logo.png", "Logo.png", "LOGO.PNG"]:
        full_path = os.path.join(BASE_DIR, fname)
        if os.path.exists(full_path):
            with open(full_path, "rb") as f:
                return base64.b64encode(f.read()).decode()
    return ""

BRAND_LOGO_B64 = load_logo_b64()

# ==============================================================================
# DATENBANK-VERWALTUNG (THREAD- & CONCURRENCY-SICHER)
# ==============================================================================

@contextmanager
def db_cursor():
    """Öffnet pro Abfrage eine saubere, isolierte SQLite-Verbindung mit WAL-Modus."""
    conn = sqlite3.connect(DB_FILE, timeout=20, check_same_thread=False)
    try:
        cur = conn.cursor()
        cur.execute("PRAGMA synchronous=NORMAL;")
        cur.execute("PRAGMA cache_size=-32000;")
        cur.execute("PRAGMA temp_store=MEMORY;")
        yield cur
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@st.cache_resource
def init_db():
    """Initialisiert Tabellen, Indizes und fehlende Spalten einmalig beim App-Start."""
    with db_cursor() as c:
        c.execute("PRAGMA journal_mode=WAL;")
        c.execute("""CREATE TABLE IF NOT EXISTS surveys (
                        code TEXT PRIMARY KEY,
                        active_q_id INTEGER,
                        is_revealed INTEGER DEFAULT 0,
                        sound_effect TEXT DEFAULT 'Plops',
                        bg_b64 TEXT DEFAULT '',
                        bg_mime TEXT DEFAULT '',
                        created_at REAL DEFAULT 0
                    )""")
        c.execute("""CREATE TABLE IF NOT EXISTS questions (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        survey_code TEXT,
                        q_type TEXT,
                        q_text TEXT,
                        options TEXT,
                        correct_answer TEXT
                    )""")
        c.execute("""CREATE TABLE IF NOT EXISTS responses (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        question_id INTEGER,
                        participant_id TEXT,
                        participant_name TEXT,
                        answer TEXT,
                        points INTEGER DEFAULT 0,
                        UNIQUE(question_id, participant_id)
                    )""")
        c.execute("""CREATE TABLE IF NOT EXISTS participants (
                        survey_code TEXT,
                        participant_id TEXT,
                        participant_name TEXT,
                        last_seen REAL,
                        PRIMARY KEY (survey_code, participant_id)
                    )""")
        c.execute("""CREATE TABLE IF NOT EXISTS reactions (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        survey_code TEXT,
                        emoji TEXT,
                        created_at REAL
                    )""")

        # Abwärtskompatible Migrationen
        alter_statements = [
            "ALTER TABLE surveys ADD COLUMN is_revealed INTEGER DEFAULT 0",
            "ALTER TABLE surveys ADD COLUMN sound_effect TEXT DEFAULT 'Plops'",
            "ALTER TABLE surveys ADD COLUMN bg_b64 TEXT DEFAULT ''",
            "ALTER TABLE surveys ADD COLUMN bg_mime TEXT DEFAULT ''",
            "ALTER TABLE surveys ADD COLUMN created_at REAL DEFAULT 0",
            "ALTER TABLE questions ADD COLUMN correct_answer TEXT",
            "ALTER TABLE responses ADD COLUMN participant_name TEXT",
            "ALTER TABLE responses ADD COLUMN points INTEGER DEFAULT 0",
        ]
        for sql in alter_statements:
            try:
                c.execute(sql)
            except sqlite3.OperationalError:
                pass

        # Performance-Indizes
        c.execute("CREATE INDEX IF NOT EXISTS idx_questions_survey ON questions(survey_code)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_responses_qid ON responses(question_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_reactions_survey ON reactions(survey_code, id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_participants_code ON participants(survey_code, last_seen)")
    return True


init_db()


# ==============================================================================
# HILFSFUNKTIONEN & CACHING
# ==============================================================================
def render_bottom_left_brand_logo(is_mobile_participant=False):
    """Zeigt das 'free APP'-Logo dauerhaft unten links an."""
    if not BRAND_LOGO_B64 or BRAND_LOGO_B64.startswith("HIER_"):
        return
    height = "72px" if is_mobile_participant else "116px"
    bottom = "10px" if is_mobile_participant else "16px"
    left = "12px" if is_mobile_participant else "20px"
    pad_box = "105px" if is_mobile_participant else "155px"
    pad_img = "6px 12px" if is_mobile_participant else "8px 16px"

    st.markdown(
        f"""
        <style>
        .brand-logo-bottom-left {{
            position: fixed;
            bottom: {bottom};
            left: {left};
            z-index: 999991;
            height: {height};
            width: auto;
            object-fit: contain;
            background: rgba(255, 255, 255, 0.92);
            padding: {pad_img};
            border-radius: 12px;
            box-shadow: 0 4px 14px rgba(0, 0, 0, 0.15);
            pointer-events: none;
        }}
        .block-container {{
            padding-bottom: {pad_box} !important;
        }}
        </style>
        <img class="brand-logo-bottom-left" src="data:image/png;base64,{BRAND_LOGO_B64}" alt="free APP" />
        """,
        unsafe_allow_html=True,
    )



def generate_unique_survey_code():
    """Erzeugt einen garantierten, noch nicht vergebenen 4-stelligen Code."""
    with db_cursor() as c:
        for _ in range(50):
            code = "".join(random.choices(string.digits, k=4))
            c.execute("SELECT 1 FROM surveys WHERE code = ?", (code,))
            if not c.fetchone():
                return code
    return "".join(random.choices(string.digits, k=5))


@st.cache_data(show_spinner=False)
def generate_qr(url: str) -> bytes:
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_H,
        box_size=10,
        border=2,
    )
    qr.add_data(url)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white").convert("RGBA")

    if BRAND_LOGO_B64 and not BRAND_LOGO_B64.startswith("HIER_"):
        try:
            logo_bytes = base64.b64decode(BRAND_LOGO_B64)
            logo = Image.open(io.BytesIO(logo_bytes)).convert("RGBA")

            qr_w, qr_h = img.size
            max_logo_size = int(qr_w * 0.24)
            logo.thumbnail((max_logo_size, max_logo_size), Image.Resampling.LANCZOS)

            pad = 8
            bg_w = logo.width + pad * 2
            bg_h = logo.height + pad * 2
            logo_bg = Image.new("RGBA", (bg_w, bg_h), (255, 255, 255, 255))
            logo_bg.paste(logo, (pad, pad), mask=logo)

            pos = ((qr_w - bg_w) // 2, (qr_h - bg_h) // 2)
            img.paste(logo_bg, pos, mask=logo_bg)
        except Exception:
            pass

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@st.cache_data(show_spinner=False)
def build_excel_template() -> bytes:
    """Erstellt die Excel-Vorlage einmalig im Cache."""
    sample_df = pd.DataFrame(
        [
            {"Typ": "MC", "Frage": "Was ist die Hauptstadt der Schweiz?", "Optionen": "Zürich, Bern, Genf", "Richtige Antwort": "Bern"},
            {"Typ": "SKALA", "Frage": "Wann wurde die Eidgenossenschaft gegründet?", "Optionen": "1200, 1500", "Richtige Antwort": "1291"},
            {"Typ": "WOLKE", "Frage": "Welches Wort fällt euch spontan ein?", "Optionen": "", "Richtige Antwort": ""},
            {"Typ": "TEXT", "Frage": "Was wünscht ihr euch für das nächste Mal?", "Optionen": "", "Richtige Antwort": ""},
        ]
    )
    excel_buf = io.BytesIO()
    with pd.ExcelWriter(excel_buf, engine="openpyxl") as writer:
        sample_df.to_excel(writer, index=False, sheet_name="Fragen")
        ws = writer.sheets["Fragen"]
        ws.column_dimensions["A"].width = 14
        ws.column_dimensions["B"].width = 45
        ws.column_dimensions["C"].width = 30
        ws.column_dimensions["D"].width = 22
        dv = DataValidation(type="list", formula1='"MC,WOLKE,SKALA,TEXT"', allow_blank=True)
        ws.add_data_validation(dv)
        dv.add("A2:A100")
    return excel_buf.getvalue()


def calculate_points(q_type: str, answer, correct_ans: str, q_opts: dict) -> int:
    if not correct_ans or not str(correct_ans).strip():
        return 0
    correct_clean = str(correct_ans).strip()
    if q_type == "Multiple-Choice":
        return 75 if str(answer).strip().lower() == correct_clean.lower() else 0
    if q_type == "Schätzfrage (Skala)":
        try:
            target = float(correct_clean)
            guess = float(answer)
            span = max(float(q_opts.get("max", 100)) - float(q_opts.get("min", 0)), 1.0)
            diff = abs(target - guess)
            return max(0, round(100 * (1 - (diff / span))))
        except (ValueError, TypeError):
            return 0
    return 0


def get_mc_display_map(choices: list) -> dict:
    """Kürzt oder nummeriert Multiple-Choice-Optionen (A, B, C...) bei langen Texten."""
    letters = string.ascii_uppercase
    use_short = any(len(c) > 25 for c in choices) or len(choices) > 4
    return {
        ch: (f"{letters[idx]} ({ch})" if use_short and idx < len(letters) else ch)
        for idx, ch in enumerate(choices)
    }


def trigger_beamer_effects(
    sound_name="Plops",
    thumbs_count=0,
    reaction_emojis=None,
    trigger_confetti=False,
    play_sound=False,
):
    """Spielt Effekte und Sounds im Beamer-Fenster ab (inkl. Cross-Origin-Schutz)."""
    reaction_emojis = reaction_emojis or []
    if not play_sound and thumbs_count <= 0 and not reaction_emojis and not trigger_confetti:
        return

    thumbs_data = [
        {
            "emoji": random.choice(["👍", "👎"]),
            "x": random.randint(8, 82),
            "y": random.randint(15, 72),
            "rot": random.randint(-22, 22),
            "delay": round(random.uniform(0.0, 0.45), 2),
            "driftY": random.randint(-95, -50),
        }
        for _ in range(min(thumbs_count, 8))
    ]

    reactions_data = [
        {
            "emoji": em,
            "x": random.randint(10, 88),
            "rot": random.randint(-28, 28),
            "delay": round(random.uniform(0.0, 0.5), 2),
        }
        for em in reaction_emojis[:15]
    ]

    uid = f"fx_{int(time.time() * 1000)}_{random.randint(100, 999)}"
    html_payload = f"""
    <div id="{uid}" style="display:none;"></div>
    <script>
    (function() {{
        let targetWin = window;
        let targetDoc = document;
        try {{
            if (window.parent && window.parent.document) {{
                targetWin = window.parent;
                targetDoc = window.parent.document;
            }}
        }} catch (err) {{
            targetWin = window;
            targetDoc = document;
        }}

        if (!targetDoc.getElementById("beamer-fx-styles")) {{
            const style = targetDoc.createElement("style");
            style.id = "beamer-fx-styles";
            style.textContent = `
                @keyframes slowThumbFade {{
                    0% {{ opacity: 0; transform: translateY(25px) scale(0.55) rotate(var(--rot)); }}
                    18% {{ opacity: 0.96; transform: translateY(0px) scale(1.12) rotate(var(--rot)); }}
                    65% {{ opacity: 0.85; transform: translateY(calc(var(--drifty) * 0.6)) scale(1.0) rotate(calc(var(--rot) * -0.5)); }}
                    100% {{ opacity: 0; transform: translateY(var(--drifty)) scale(0.88) rotate(var(--rot)); }}
                }}
                .beamer-giant-thumb {{
                    position: fixed; z-index: 9999998; font-size: 155px; line-height: 1;
                    pointer-events: none; user-select: none;
                    animation: slowThumbFade 4.4s cubic-bezier(0.22, 1, 0.36, 1) forwards;
                    filter: drop-shadow(0 12px 24px rgba(0,0,0,0.35));
                }}
                @keyframes floatPauseReaction {{
                    0% {{ opacity: 0; bottom: 2vh; transform: scale(0.5) rotate(0deg); }}
                    15% {{ opacity: 1; transform: scale(1.15) rotate(var(--rot)); }}
                    80% {{ opacity: 0.9; }}
                    100% {{ opacity: 0; bottom: 82vh; transform: scale(0.95) rotate(calc(var(--rot) * -1)); }}
                }}
                .beamer-pause-reaction {{
                    position: fixed; z-index: 9999997; font-size: 72px; line-height: 1;
                    pointer-events: none; user-select: none;
                    animation: floatPauseReaction 3.6s ease-out forwards;
                    filter: drop-shadow(0 6px 12px rgba(0,0,0,0.25));
                }}
                @keyframes confettiDrop {{
                    0% {{ transform: translateY(-10vh) rotate(0deg); opacity: 1; }}
                    85% {{ opacity: 1; }}
                    100% {{ transform: translateY(108vh) rotate(720deg); opacity: 0; }}
                }}
                .beamer-confetti-piece {{
                    position: fixed; top: -20px; z-index: 9999999; pointer-events: none;
                    animation: confettiDrop linear forwards;
                }}
            `;
            targetDoc.head.appendChild(style);
        }}

        const spawn = (items, className, ttl, isThumb) => {{
            items.forEach(item => {{
                const el = targetDoc.createElement("div");
                el.className = className;
                el.textContent = item.emoji;
                el.style.left = item.x + "vw";
                if (isThumb) {{
                    el.style.top = item.y + "vh";
                    el.style.setProperty("--drifty", item.driftY + "px");
                }}
                el.style.setProperty("--rot", item.rot + "deg");
                el.style.animationDelay = item.delay + "s";
                targetDoc.body.appendChild(el);
                setTimeout(() => el.remove(), ttl);
            }});
        }};

        spawn({json.dumps(thumbs_data)}, "beamer-giant-thumb", 5000, true);
        spawn({json.dumps(reactions_data)}, "beamer-pause-reaction", 4200, false);

        if ({"true" if trigger_confetti else "false"}) {{
            const colors = ["#ff3b30", "#ff9500", "#ffcc00", "#34c759", "#007aff", "#af52de", "#ff2d55"];
            for (let i = 0; i < 95; i++) {{
                const p = targetDoc.createElement("div");
                p.className = "beamer-confetti-piece";
                p.style.left = (Math.random() * 100) + "vw";
                p.style.width = (8 + Math.random() * 9) + "px";
                p.style.height = (12 + Math.random() * 12) + "px";
                p.style.backgroundColor = colors[Math.floor(Math.random() * colors.length)];
                p.style.borderRadius = Math.random() > 0.5 ? "50%" : "2px";
                p.style.animationDuration = (2.8 + Math.random() * 2.4) + "s";
                p.style.animationDelay = (Math.random() * 1.1) + "s";
                targetDoc.body.appendChild(p);
                setTimeout(() => p.remove(), 5800);
            }}
        }}

        const playRequested = {"true" if play_sound else "false"};
        const soundType = "{sound_name}";

        if (playRequested && soundType !== "Stumm") {{
            try {{
                const AudioCtx = targetWin.AudioContext || targetWin.webkitAudioContext;
                if (!targetWin._sharedAudioCtx) {{
                    targetWin._sharedAudioCtx = new AudioCtx();
                }}
                const ctx = targetWin._sharedAudioCtx;
                if (ctx.state === "suspended") ctx.resume();
                const now = ctx.currentTime + 0.02;

                const makeNoise = (duration, filterType, freqStart, freqEnd, gainStart) => {{
                    const bufSize = Math.floor(ctx.sampleRate * duration);
                    const buffer = ctx.createBuffer(1, bufSize, ctx.sampleRate);
                    const data = buffer.getChannelData(0);
                    for (let i = 0; i < bufSize; i++) data[i] = Math.random() * 2 - 1;
                    const noise = ctx.createBufferSource();
                    noise.buffer = buffer;
                    const filter = ctx.createBiquadFilter();
                    filter.type = filterType;
                    filter.frequency.setValueAtTime(freqStart, now);
                    if (freqEnd) filter.frequency.exponentialRampToValueAtTime(freqEnd, now + duration * 0.95);
                    const gain = ctx.createGain();
                    gain.gain.setValueAtTime(gainStart, now);
                    gain.gain.exponentialRampToValueAtTime(0.001, now + duration);
                    noise.connect(filter); filter.connect(gain); gain.connect(ctx.destination);
                    noise.start(now);
                }};

                if (soundType === "Plops") {{
                    const osc = ctx.createOscillator();
                    const gain = ctx.createGain();
                    osc.type = "sine";
                    osc.frequency.setValueAtTime(260, now);
                    osc.frequency.exponentialRampToValueAtTime(760, now + 0.16);
                    gain.gain.setValueAtTime(0.65, now);
                    gain.gain.exponentialRampToValueAtTime(0.001, now + 0.19);
                    osc.connect(gain); gain.connect(ctx.destination);
                    osc.start(now); osc.stop(now + 0.2);
                }} else if (soundType === "Stein ins Wasser") {{
                    const osc = ctx.createOscillator();
                    const gain = ctx.createGain();
                    osc.type = "sine";
                    osc.frequency.setValueAtTime(580, now);
                    osc.frequency.exponentialRampToValueAtTime(150, now + 0.13);
                    osc.frequency.exponentialRampToValueAtTime(480, now + 0.30);
                    gain.gain.setValueAtTime(0.6, now);
                    gain.gain.exponentialRampToValueAtTime(0.001, now + 0.35);
                    osc.connect(gain); gain.connect(ctx.destination);
                    osc.start(now); osc.stop(now + 0.37);
                }} else if (soundType === "Explosion") {{
                    makeNoise(0.85, "lowpass", 520, 42, 0.9);
                }} else if (soundType === "Gewehrschuss") {{
                    makeNoise(0.4, "highpass", 280, null, 1.0);
                }} else if (soundType === "Applaus") {{
                    for (let k = 0; k < 10; k++) {{
                        const delay = k * 0.08 + Math.random() * 0.04;
                        const bufSize = Math.floor(ctx.sampleRate * 0.16);
                        const buffer = ctx.createBuffer(1, bufSize, ctx.sampleRate);
                        const data = buffer.getChannelData(0);
                        for (let i = 0; i < bufSize; i++) data[i] = Math.random() * 2 - 1;
                        const noise = ctx.createBufferSource();
                        noise.buffer = buffer;
                        const filter = ctx.createBiquadFilter();
                        filter.type = "bandpass";
                        filter.frequency.value = 1150 + Math.random() * 550;
                        const gain = ctx.createGain();
                        gain.gain.setValueAtTime(0.45, now + delay);
                        gain.gain.exponentialRampToValueAtTime(0.001, now + delay + 0.15);
                        noise.connect(filter); filter.connect(gain); gain.connect(ctx.destination);
                        noise.start(now + delay);
                    }}
                }}
            }} catch(e) {{}}
        }}
    }})();
    </script>
    """
    st.components.v1.html(html_payload, height=0, width=0)
    
def render_mobile_top_right_logo(bg_b64: str, bg_mime: str):
    if not bg_b64:
        return
    st.markdown(
        f"""
        <style>
        .mobile-top-right-logo {{
            position: fixed;
            top: 10px;
            right: 12px;
            z-index: 999990;
            max-height: 75px;
            max-width: 150px;
            object-fit: contain;
            border-radius: 10px;
            background: rgba(255, 255, 255, 0.92);
            padding: 4px 8px;
            box-shadow: 0 3px 10px rgba(0, 0, 0, 0.14);
            pointer-events: none;
        }}
        .block-container {{
            padding-top: 88px !important;
        }}
        </style>
        <img class="mobile-top-right-logo" src="data:{bg_mime};base64,{bg_b64}" alt="Logo" />
        """,
        unsafe_allow_html=True,
    )


def render_top_right_logo_css(bg_b64: str, bg_mime: str, is_admin_preview: bool = False):
    if not bg_b64:
        return
    if is_admin_preview:
        st.markdown(
            f'<div style="text-align: right; margin-bottom: 10px;">'
            f'<img src="data:{bg_mime};base64,{bg_b64}" style="max-height: 200px; max-width: 400px; object-fit: contain; border-radius: 10px;" />'
            f'</div>',
            unsafe_allow_html=True,
        )
    else:
        st.markdown(
            f"""
            <style>
            .beamer-prominent-logo {{
                position: fixed; top: 18px; right: 22px; z-index: 999990;
                max-height: 300px; max-width: 600px; object-fit: contain;
                border-radius: 12px; background: rgba(255, 255, 255, 0.9);
                padding: 8px 12px; box-shadow: 0 6px 20px rgba(0, 0, 0, 0.16);
                pointer-events: none;
            }}
            .block-container {{ padding-right: 22px !important; }}
            </style>
            <img class="beamer-prominent-logo" src="data:{bg_mime};base64,{bg_b64}" alt="Logo" />
            """,
            unsafe_allow_html=True,
        )

def get_lobby_participants(survey_code: str) -> list:
    cutoff = time.time() - 45
    with db_cursor() as c:
        c.execute(
            """SELECT participant_name FROM participants
               WHERE survey_code = ? AND last_seen >= ?
               ORDER BY participant_name ASC""",
            (survey_code, cutoff),
        )
        return [r[0] for r in c.fetchall() if r[0]]

@st.cache_data(show_spinner=False, ttl=300)
def build_wordcloud_png(answers_tuple: tuple) -> bytes:
    import matplotlib.pyplot as plt
    from wordcloud import WordCloud

    text = " ".join(answers_tuple)
    wc = WordCloud(width=900, height=450, background_color="white", colormap="viridis").generate(text)
    fig, ax = plt.subplots(figsize=(10, 5))
    ax.imshow(wc, interpolation="bilinear")
    ax.axis("off")
    buf = io.BytesIO()
    fig.savefig(buf, format="PNG", bbox_inches="tight", pad_inches=0.1)
    plt.close(fig)
    return buf.getvalue()


# ==============================================================================
# PRÄSENTATIONS-ANSICHT (BEAMER & ADMIN-VORSCHAU)
# ==============================================================================
def render_presentation_stage(survey_code: str, base_url: str, is_admin_preview=False):
    with db_cursor() as c:
        c.execute(
            "SELECT active_q_id, is_revealed, sound_effect, bg_b64, bg_mime FROM surveys WHERE code = ?",
            (survey_code,),
        )
        srv = c.fetchone()

    if not srv:
        st.error("Diese Umfrage existiert nicht (mehr).")
        return

    bg_b64, bg_mime = srv[3] or "", srv[4] or ""
    render_top_right_logo_css(bg_b64, bg_mime, is_admin_preview=is_admin_preview)

    if not is_admin_preview:
        render_bottom_left_brand_logo(is_mobile_participant=False)
        st.markdown(
            """
            <style>
            [data-testid="stSidebar"], [data-testid="collapsedControl"], header[data-testid="stHeader"] {
                display: none !important;
            }
            </style>
            """,
            unsafe_allow_html=True,
        )
        if st.button("🔊 Ton testen & aktivieren", key="unlock_audio_btn", help="Aktiviert Browser-Audio für den Beamer"):
            with db_cursor() as c:
                c.execute("SELECT sound_effect FROM surveys WHERE code = ?", (survey_code,))
                s_row = c.fetchone()
            snd_test = s_row[0] if s_row and s_row[0] != "Stumm" else "Plops"
            trigger_beamer_effects(sound_name=snd_test, thumbs_count=1, play_sound=True)

    join_url = f"{base_url.rstrip('/')}/?code={survey_code}"

    @st.fragment(run_every="2.5s")
    def live_stage_fragment():
        with db_cursor() as c_live:
            c_live.execute("SELECT active_q_id, is_revealed, sound_effect FROM surveys WHERE code = ?", (survey_code,))
            s_row = c_live.fetchone()
            if not s_row:
                st.error("Umfrage beendet.")
                return

            q_id_now, revealed_now, snd_now = s_row[0], bool(s_row[1]), s_row[2] or "Plops"

            prev_q_key = f"prev_q_stage_{is_admin_preview}"
            prev_q_val = st.session_state.get(prev_q_key, None)
            st.session_state[prev_q_key] = q_id_now
            fire_confetti = q_id_now == -1 and prev_q_val != -1 and not is_admin_preview

        # 1. WARTESAAL / LOBBY
        if q_id_now is None:
            col_instr, col_qr, col_lobby = st.columns([1.35, 1.0, 1.25], gap="medium")

            with col_instr:
                st.title(f"Willkommen zur Umfrage `{survey_code}` 👋")
                st.subheader("So nimmst du teil:")
                st.markdown(
                    f"""
                    1. Öffne am Smartphone oder Tablet: **{base_url}**
                    2. Gib den Umfrage-Code **`{survey_code}`** ein *(oder scanne den QR-Code)*
                    3. Trage deinen Namen ein und warte auf die erste Frage!
                    """
                )

            with col_qr:
                st.markdown('<div style="margin-top: 85px;"></div>', unsafe_allow_html=True)
                st.image(generate_qr(join_url), width=230)

            with col_lobby:
                st.markdown('<div style="margin-top: 235px;"></div>', unsafe_allow_html=True)
                lobby_users = get_lobby_participants(survey_code)
                st.subheader(f"👥 Teilnehmer-Lobby ({len(lobby_users)} verbunden)")
                if lobby_users:
                    badges = " ".join(
                        [
                            f'<span style="display:inline-block; background:#eef2ff; color:#1e3a8a; '
                            f'padding:6px 14px; margin:4px; border-radius:20px; font-weight:600; '
                            f'font-size:1.05rem;">🙋 {u}</span>'
                            for u in lobby_users
                        ]
                    )
                    st.markdown(badges, unsafe_allow_html=True)
                else:
                    st.info("Warte auf die ersten Teilnehmer...")
            return

        # 2. RANGLISTE / SIEGEREHRUNG
        if q_id_now == -1:
            if fire_confetti:
                trigger_beamer_effects(sound_name="Applaus", trigger_confetti=True, play_sound=True)

            st.title("🏆 Aktuelle Rangliste & Punkte")
            with db_cursor() as c_live:
                c_live.execute(
                    """SELECT r.participant_name, SUM(r.points) as total_pts, COUNT(CASE WHEN r.points > 0 THEN 1 END) as hits
                       FROM responses r
                       JOIN questions q ON r.question_id = q.id
                       WHERE q.survey_code = ?
                       GROUP BY r.participant_name
                       ORDER BY total_pts DESC, hits DESC""",
                    (survey_code,),
                )
                ranking = c_live.fetchall()

            if not ranking:
                st.info("Noch keine Punkte vorhanden.")
            else:
                medals = ["🥇", "🥈", "🥉"]
                for idx, (p_name, pts, hits) in enumerate(ranking):
                    prefix = medals[idx] if idx < 3 else f"**{idx + 1}.**"
                    st.subheader(f"{prefix} {p_name} — **{pts} Punkte** ({hits} Treffer)")
            return

        # 3. AKTIVE FRAGE
        with db_cursor() as c_live:
            c_live.execute("SELECT q_type, q_text, options, correct_answer FROM questions WHERE id = ?", (q_id_now,))
            q_row = c_live.fetchone()
            if not q_row:
                return
            q_type, q_text, q_opts, q_corr = q_row[0], q_row[1], json.loads(q_row[2]), q_row[3]

            c_live.execute("SELECT answer FROM responses WHERE question_id = ?", (q_id_now,))
            answers = [r[0] for r in c_live.fetchall()]

        count_key = f"last_ans_count_{q_id_now}_{is_admin_preview}"
        if count_key not in st.session_state:
            st.session_state[count_key] = len(answers)
        elif len(answers) > st.session_state[count_key]:
            new_arrivals = len(answers) - st.session_state[count_key]
            st.session_state[count_key] = len(answers)
            if not revealed_now and not is_admin_preview:
                trigger_beamer_effects(
                    sound_name=snd_now,
                    thumbs_count=new_arrivals,
                    play_sound=(snd_now != "Stumm"),
                )

        lobby_count = len(get_lobby_participants(survey_code))

        # KOPFBEREICH: Links Frage/Metrik | Mitte Lösung (neben Admin-Bild) | Rechts Platz für Admin-Bild
        col_q_left, col_sol_mid, col_admin_spacer = st.columns([1.25, 1.1, 1.15], gap="medium")

        with col_q_left:
            st.title(f"❓ {q_text}")
            st.caption(f"Umfrage-Code: {survey_code} | Typ: {q_type}")
            st.metric("Eingegangene Antworten", f"{len(answers)} / {max(lobby_count, len(answers))}")

        with col_sol_mid:
            if revealed_now and q_corr and str(q_corr).strip():
                display_solution = str(q_corr).strip()
                if q_type == "Multiple-Choice":
                    d_map = get_mc_display_map(q_opts.get("choices", []))
                    for orig_c, disp_c in d_map.items():
                        if orig_c.strip().lower() == display_solution.lower():
                            display_solution = disp_c
                            break
                st.markdown(
                    f"""
                    <div style="background-color:#d4edda; border-left:8px solid #28a745; padding:18px 24px; border-radius:12px; margin-top:8px; box-shadow: 0 4px 12px rgba(0,0,0,0.06);">
                        <span style="color:#155724; font-size:1.05rem; font-weight:700; text-transform:uppercase; letter-spacing:1px;">✅ Lösung</span><br>
                        <span style="color:#155724; font-size:2.1rem; font-weight:800; line-height:1.2;">{display_solution}</span>
                    </div>
                    """,
                    unsafe_allow_html=True,
                )

        if not revealed_now:
            if q_type == "Multiple-Choice":
                d_map = get_mc_display_map(q_opts.get("choices", []))
                for disp_label in d_map.values():
                    st.markdown(f"### • {disp_label}")
            else:
                st.info("⏳ Abstimmung läuft – gib jetzt deine Antwort am Smartphone ein!")
            return

        if not answers:
            st.warning("Es wurden keine Antworten abgegeben.")
            return

        # AUSWERTUNG / DIAGRAMM
        if q_type == "Multiple-Choice":
            d_map = get_mc_display_map(q_opts.get("choices", []))
            counts = {d_map[ch]: answers.count(ch) for ch in q_opts.get("choices", [])}
            df = pd.DataFrame(list(counts.items()), columns=["Antwort", "Stimmen"])
            st.bar_chart(df.set_index("Antwort"), height=330)

        elif q_type == "Wortwolke":
            st.image(build_wordcloud_png(tuple(answers)), use_container_width=True)

        elif q_type == "Schätzfrage (Skala)":
            nums = [float(a) for a in answers]
            avg = sum(nums) / len(nums)
            st.subheader(f"📊 Durchschnitt: **{avg:.1f}**")
            df = pd.DataFrame(nums, columns=["Schätzung"])
            st.bar_chart(df["Schätzung"].value_counts().sort_index(), height=310)

        elif q_type == "Offener Text":
            cols = st.columns(3)
            for idx, ans in enumerate(reversed(answers)):
                with cols[idx % 3]:
                    st.info(ans)

    live_stage_fragment()
# ==============================================================================
# ROUTING & SESSION-INITIALISIERUNG
# ==============================================================================
if "participant_id" not in st.session_state:
    st.session_state.participant_id = "".join(random.choices(string.ascii_letters + string.digits, k=12))
if "participant_name" not in st.session_state:
    st.session_state.participant_name = ""

admin_code = str(st.query_params["admin"]).strip() if "admin" in st.query_params else None
beamer_code = str(st.query_params["beamer"]).strip() if "beamer" in st.query_params else None

host_header = st.context.headers.get("Host", "localhost:8501")
protocol = "http" if "localhost" in host_header or "127.0.0.1" in host_header else "https"
default_base_url = f"{protocol}://{host_header}"


# ==============================================================================
# 1. BEAMER-ANSICHT
# ==============================================================================
if beamer_code:
    render_presentation_stage(beamer_code, default_base_url, is_admin_preview=False)


# ==============================================================================
# 2. ADMINISTRATOR-STEUERPULT
# ==============================================================================
elif admin_code:
    with db_cursor() as c:
        c.execute("SELECT active_q_id, is_revealed, sound_effect FROM surveys WHERE code = ?", (admin_code,))
        survey = c.fetchone()

    if not survey:
        st.error("Diese Umfrage existiert nicht (mehr).")
        if st.button("Zurück zur Startseite"):
            st.query_params.clear()
            st.rerun()
        st.stop()

    active_q_id, is_revealed_db, current_sound = survey[0], bool(survey[1]), survey[2] or "Plops"

    with st.sidebar:
        st.header(f"🔑 Umfrage-Code: {admin_code}")
        base_url = st.text_input("App-URL (für Links & QR-Code):", value=default_base_url)
        beamer_url = f"{base_url.rstrip('/')}/?beamer={admin_code}"

        st.link_button("🖥️ Beamer-Ansicht in neuem Tab öffnen", beamer_url, type="primary", use_container_width=True)
        st.caption("Klicke im Beamer-Tab einmal auf '🔊 Ton testen & aktivieren', damit Browser-Audio entsperrt ist.")

        st.divider()
        st.subheader("🔊 Ton im Beamer-Tab")
        sound_options = ["Plops", "Stein ins Wasser", "Explosion", "Applaus", "Gewehrschuss", "Stumm"]
        sel_idx = sound_options.index(current_sound) if current_sound in sound_options else 0
        chosen_sound = st.selectbox("Systemton bei neuer Antwort:", sound_options, index=sel_idx)
        if chosen_sound != current_sound:
            with db_cursor() as c:
                c.execute("UPDATE surveys SET sound_effect = ? WHERE code = ?", (chosen_sound, admin_code))
            current_sound = chosen_sound

        st.divider()
        st.subheader("📂 Fragen aus Excel importieren")
        st.download_button(
            label="📥 Excel-Vorlage herunterladen",
            data=build_excel_template(),
            file_name="quiz_umfrage_vorlage.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            key="dl_tpl_btn",
            use_container_width=True,
        )

        uploaded_file = st.file_uploader("Ausgefüllte Excel-Datei (.xlsx)", type=["xlsx", "xls"])
        if uploaded_file and st.button("📤 Excel einlesen", use_container_width=True):
            df_in = pd.read_excel(uploaded_file)
            imported_count = 0
            with db_cursor() as c:
                for _, row in df_in.iterrows():
                    if pd.isna(row.iloc[0]) or pd.isna(row.iloc[1]):
                        continue
                    t_raw = str(row.iloc[0]).strip().upper()
                    q_txt = str(row.iloc[1]).strip()
                    opt_raw = str(row.iloc[2]).strip() if len(row) > 2 and not pd.isna(row.iloc[2]) else ""
                    corr_raw = str(row.iloc[3]).strip() if len(row) > 3 and not pd.isna(row.iloc[3]) else ""
                    if corr_raw.endswith(".0"):
                        corr_raw = corr_raw[:-2]

                    if t_raw == "MC" and opt_raw:
                        choices = [x.strip() for x in opt_raw.split(",") if x.strip()]
                        c.execute(
                            "INSERT INTO questions (survey_code, q_type, q_text, options, correct_answer) VALUES (?, ?, ?, ?, ?)",
                            (admin_code, "Multiple-Choice", q_txt, json.dumps({"choices": choices}), corr_raw),
                        )
                        imported_count += 1
                    elif t_raw == "WOLKE":
                        c.execute(
                            "INSERT INTO questions (survey_code, q_type, q_text, options, correct_answer) VALUES (?, ?, ?, ?, ?)",
                            (admin_code, "Wortwolke", q_txt, json.dumps({}), ""),
                        )
                        imported_count += 1
                    elif t_raw == "SKALA":
                        bounds = [int(float(x.strip())) for x in opt_raw.split(",")] if opt_raw else [0, 100]
                        c.execute(
                            "INSERT INTO questions (survey_code, q_type, q_text, options, correct_answer) VALUES (?, ?, ?, ?, ?)",
                            (admin_code, "Schätzfrage (Skala)", q_txt, json.dumps({"min": bounds[0], "max": bounds[1]}), corr_raw),
                        )
                        imported_count += 1
                    elif t_raw == "TEXT":
                        c.execute(
                            "INSERT INTO questions (survey_code, q_type, q_text, options, correct_answer) VALUES (?, ?, ?, ?, ?)",
                            (admin_code, "Offener Text", q_txt, json.dumps({}), ""),
                        )
                        imported_count += 1
            st.success(f"{imported_count} Fragen importiert!")
            st.rerun()

        st.divider()
        st.subheader("🖼️ Bild oben rechts (max. 5 MB)")
        logo_file = st.file_uploader("Bild hochladen (JPG/PNG, max. 5 MB)", type=["jpg", "jpeg", "png"], key="logo_uploader")
        if logo_file:
            file_bytes = logo_file.read()
            if len(file_bytes) > 5 * 1024 * 1024:
                st.error("⚠️ Die Datei ist größer als 5 MB.")
            else:
                b64_img = base64.b64encode(file_bytes).decode()
                with db_cursor() as c:
                    c.execute("UPDATE surveys SET bg_b64 = ?, bg_mime = ? WHERE code = ?", (b64_img, logo_file.type, admin_code))
                st.success("Bild oben rechts im Beamer-Tab gesetzt!")
        if st.button("Bild oben rechts entfernen", use_container_width=True):
            with db_cursor() as c:
                c.execute("UPDATE surveys SET bg_b64 = '', bg_mime = '' WHERE code = ?", (admin_code,))
            st.rerun()
    st.title(f"🎛️ Admin-Steuerpult (Code: {admin_code})")
    st.info(f"👉 **Beamer-Link:** {beamer_url} – im neuen Tab öffnen, auf den Beamer ziehen und oben links auf **🔊 Ton testen & aktivieren** klicken.")

    tab_ctrl, tab_new, tab_preview = st.tabs(["🎮 Regie & Fragenliste", "➕ Neue Frage erstellen", "👁️ Live-Vorschau (Beamer-Bild)"])

    with tab_ctrl:
        @st.fragment(run_every="3.5s")
        def admin_lobby_bar():
            names_now = get_lobby_participants(admin_code)
            if names_now:
                st.success(f"👥 **Teilnehmer-Lobby ({len(names_now)} online):** " + ", ".join(names_now))
            else:
                st.caption("👥 Noch keine Teilnehmer in der Lobby verbunden.")

        admin_lobby_bar()

        col_top1, col_top2, col_top3 = st.columns(3)
        with col_top1:
            if st.button("⏸️ Warteraum / Beitrittscode zeigen", use_container_width=True):
                with db_cursor() as c:
                    c.execute("UPDATE surveys SET active_q_id = NULL, is_revealed = 0 WHERE code = ?", (admin_code,))
                st.rerun()
        with col_top2:
            if st.button("🏆 Rangliste + Konfetti auf Beamer", type="primary", use_container_width=True):
                with db_cursor() as c:
                    c.execute("UPDATE surveys SET active_q_id = -1, is_revealed = 0 WHERE code = ?", (admin_code,))
                st.rerun()
        with col_top3:
            st.link_button("🖥️ Beamer-Tab öffnen", beamer_url, use_container_width=True)

        st.divider()

        if active_q_id and active_q_id > 0:
            with db_cursor() as c:
                c.execute("SELECT q_type, q_text, correct_answer FROM questions WHERE id = ?", (active_q_id,))
                act_row = c.fetchone()
            if act_row:
                st.subheader(f"🟢 Aktiv auf dem Beamer: {act_row[1]}")
                st.caption(f"Typ: {act_row[0]} | Hinterlegte Lösung: **{act_row[2] or 'Keine'}**")

                new_reveal_state = st.toggle(
                    "👁️ Auswertung & Lösung auf dem Beamer veröffentlichen (schließt die Frage für Teilnehmer!)",
                    value=is_revealed_db,
                    key=f"reveal_{active_q_id}",
                )
                if new_reveal_state != is_revealed_db:
                    with db_cursor() as c:
                        c.execute("UPDATE surveys SET is_revealed = ? WHERE code = ?", (1 if new_reveal_state else 0, admin_code))
                    st.rerun()
            st.divider()

        with db_cursor() as c:
            c.execute("SELECT id, q_type, q_text, correct_answer FROM questions WHERE survey_code = ? ORDER BY id ASC", (admin_code,))
            all_qs = c.fetchall()

        st.subheader(f"📋 Vorbereitete Fragen ({len(all_qs)})")
        if not all_qs:
            st.write("Noch keine Fragen vorhanden. Erstelle eine unter **➕ Neue Frage erstellen** oder importiere eine Excel-Datei.")
        else:
            for idx_q, (q_id, qt, qtxt, qcorr_admin) in enumerate(all_qs, start=1):
                col_q, col_info, col_del = st.columns([5, 3, 1])
                with col_q:
                    is_curr = q_id == active_q_id
                    btn_label = f"🟢 Live: {idx_q}. {qtxt}" if is_curr else f"▶️ Starten: {idx_q}. {qtxt}"
                    if st.button(btn_label, key=f"q_btn_{q_id}", use_container_width=True, type="primary" if is_curr else "secondary"):
                        with db_cursor() as c:
                            c.execute("UPDATE surveys SET active_q_id = ?, is_revealed = 0 WHERE code = ?", (q_id, admin_code))
                        st.rerun()
                with col_info:
                    st.caption(f"{qt} | Lösung: {qcorr_admin if qcorr_admin else '–'}")
                with col_del:
                    if st.button("🗑️", key=f"del_q_{q_id}", help="Frage löschen"):
                        with db_cursor() as c:
                            if q_id == active_q_id:
                                c.execute("UPDATE surveys SET active_q_id = NULL, is_revealed = 0 WHERE code = ?", (admin_code,))
                            c.execute("DELETE FROM responses WHERE question_id = ?", (q_id,))
                            c.execute("DELETE FROM questions WHERE id = ?", (q_id,))
                        st.rerun()

            st.write("")
            if st.button("🧹 Alle Fragen löschen"):
                with db_cursor() as c:
                    c.execute("UPDATE surveys SET active_q_id = NULL, is_revealed = 0 WHERE code = ?", (admin_code,))
                    c.execute("DELETE FROM responses WHERE question_id IN (SELECT id FROM questions WHERE survey_code = ?)", (admin_code,))
                    c.execute("DELETE FROM questions WHERE survey_code = ?", (admin_code,))
                st.rerun()

        with db_cursor() as c:
            c.execute(
                """SELECT r.participant_name, SUM(r.points) as total_pts, COUNT(CASE WHEN r.points > 0 THEN 1 END) as hits
                   FROM responses r
                   JOIN questions q ON r.question_id = q.id
                   WHERE q.survey_code = ?
                   GROUP BY r.participant_name
                   ORDER BY total_pts DESC, hits DESC""",
                (admin_code,),
            )
            ranking = c.fetchall()

            c.execute(
                """SELECT q.id, q.q_type, q.q_text, q.correct_answer, r.participant_name, r.answer, r.points
                   FROM responses r
                   JOIN questions q ON r.question_id = q.id
                   WHERE q.survey_code = ?
                   ORDER BY q.id ASC, r.points DESC""",
                (admin_code,),
            )
            raw_details = c.fetchall()

        if raw_details:
            st.divider()
            export_buf = io.BytesIO()
            with pd.ExcelWriter(export_buf, engine="openpyxl") as writer:
                df_rank = pd.DataFrame(ranking, columns=["Teilnehmer", "Gesamtpunkte", "Treffer"])
                df_rank.insert(0, "Rang", range(1, len(df_rank) + 1))
                df_rank.to_excel(writer, index=False, sheet_name="Rangliste")

                df_det = pd.DataFrame(raw_details, columns=["Frage-ID", "Typ", "Frage", "Musterlösung", "Teilnehmer", "Antwort", "Punkte"])
                df_det.to_excel(writer, index=False, sheet_name="Einzelantworten")

            st.download_button(
                label="📊 Komplett-Auswertung als Excel herunterladen",
                data=export_buf.getvalue(),
                file_name=f"auswertung_umfrage_{admin_code}.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                use_container_width=True,
            )

    with tab_new:
        q_type = st.selectbox("Fragetyp", ["Multiple-Choice", "Wortwolke", "Schätzfrage (Skala)", "Offener Text"])
        q_text = st.text_input("Frage:")

        options_data = {}
        correct_val = ""
        if q_type == "Multiple-Choice":
            opts_raw = st.text_area("Antwortmöglichkeiten (eine pro Zeile):", "Ja\nNein\nVielleicht")
            options_data = {"choices": [o.strip() for o in opts_raw.split("\n") if o.strip()]}
            correct_val = st.text_input("Richtige Antwort (optional, für Punkte):")
        elif q_type == "Schätzfrage (Skala)":
            col1, col2 = st.columns(2)
            min_v = col1.number_input("Minimum", value=0)
            max_v = col2.number_input("Maximum", value=100)
            options_data = {"min": min_v, "max": max_v}
            correct_val = st.text_input("Exakte Lösungszahl (optional, für Punkte):")

        col_add1, col_add2 = st.columns(2)
        with col_add1:
            if st.button("💾 Speichern (in Liste einreihen)", use_container_width=True):
                if q_text.strip():
                    with db_cursor() as c:
                        c.execute(
                            "INSERT INTO questions (survey_code, q_type, q_text, options, correct_answer) VALUES (?, ?, ?, ?, ?)",
                            (admin_code, q_type, q_text.strip(), json.dumps(options_data), correct_val.strip()),
                        )
                    st.success("Frage zur Liste hinzugefügt!")
                    st.rerun()
                else:
                    st.warning("Bitte gib zuerst eine Frage ein.")
        with col_add2:
            if st.button("🚀 Speichern & sofort live schalten", type="primary", use_container_width=True):
                if q_text.strip():
                    with db_cursor() as c:
                        c.execute(
                            "INSERT INTO questions (survey_code, q_type, q_text, options, correct_answer) VALUES (?, ?, ?, ?, ?)",
                            (admin_code, q_type, q_text.strip(), json.dumps(options_data), correct_val.strip()),
                        )
                        new_q_id = c.lastrowid
                        c.execute("UPDATE surveys SET active_q_id = ?, is_revealed = 0 WHERE code = ?", (new_q_id, admin_code))
                    st.rerun()
                else:
                    st.warning("Bitte gib zuerst eine Frage ein.")

    with tab_preview:
        st.caption("Vorschau dessen, was aktuell im Beamer-Tab angezeigt wird:")
        render_presentation_stage(admin_code, base_url, is_admin_preview=True)
# ==============================================================================
# 3. TEILNEHMER-ANSICHT & STARTSEITE
# ==============================================================================
else:
    render_bottom_left_brand_logo(is_mobile_participant=True)

    survey_code = str(st.query_params["code"]).strip() if "code" in st.query_params else ""
    url_name = str(st.query_params["name"]).strip() if "name" in st.query_params else ""
    if url_name and not st.session_state.participant_name:
        st.session_state.participant_name = url_name

    survey_exists = False
    bg_b64, bg_mime = "", ""
    if survey_code:
        with db_cursor() as c:
            c.execute("SELECT bg_b64, bg_mime FROM surveys WHERE code = ?", (survey_code,))
            row = c.fetchone()
            if row is not None:
                survey_exists = True
                bg_b64, bg_mime = row[0] or "", row[1] or "image/png"


    if not survey_exists:
        st.title("📊 Live-Umfrage & Quiz")
        if survey_code:
            st.warning(f"Umfrage `{survey_code}` wurde nicht gefunden.")

        col1, col2 = st.columns(2)
        with col1:
            st.subheader("🙋 Für Teilnehmer")
            code_input = st.text_input("4-stelliger Umfrage-Code:", value=survey_code, max_chars=4, placeholder="z.B. 4829")
            name_input = st.text_input("Dein Name / Spitzname:", value=st.session_state.participant_name, max_chars=25)
            if st.button("Teilnehmen", type="primary", use_container_width=True):
                if not name_input.strip():
                    st.error("Bitte gib deinen Namen ein.")
                else:
                    with db_cursor() as c:
                        c.execute("SELECT code FROM surveys WHERE code = ?", (code_input.strip(),))
                        found = c.fetchone()
                    if found:
                        clean_name = name_input.strip()
                        st.session_state.participant_name = clean_name
                        st.query_params["code"] = code_input.strip()
                        st.query_params["name"] = clean_name
                        st.rerun()
                    else:
                        st.error("Umfrage-Code nicht gefunden.")

        with col2:
            st.subheader("⚙️ Für Administratoren")
            st.write("Starte eine neue Umfrage mit separatem Steuerpult & Beamer-Bildschirm.")
            if st.button("Neue Umfrage erstellen", use_container_width=True):
                new_code = generate_unique_survey_code()
                with db_cursor() as c:
                    c.execute(
                        "INSERT INTO surveys (code, active_q_id, is_revealed, sound_effect, created_at) VALUES (?, NULL, 0, 'Plops', ?)",
                        (new_code, time.time()),
                    )
                st.query_params["admin"] = new_code
                st.rerun()

    else:
        render_mobile_top_right_logo(bg_b64, bg_mime)
        if not st.session_state.participant_name:

            st.title(f"Willkommen zur Umfrage `{survey_code}` 👋")
            name_qr = st.text_input("Bitte gib kurz deinen Namen ein:", max_chars=25)
            if st.button("Los geht's!", type="primary", use_container_width=True):
                if name_qr.strip():
                    clean_name = name_qr.strip()
                    st.session_state.participant_name = clean_name
                    st.query_params["name"] = clean_name
                    st.rerun()
                else:
                    st.warning("Bitte einen Namen eingeben.")
            st.stop()

        st.caption(f"Umfrage: **{survey_code}** | Teilnehmer: **{st.session_state.participant_name}**")

        @st.fragment(run_every="4.5s")
        def participant_view():
            with db_cursor() as c_part:
                c_part.execute("SELECT active_q_id, is_revealed FROM surveys WHERE code = ?", (survey_code,))
                res = c_part.fetchone()
                if not res:
                    st.error("Die Umfrage wurde beendet.")
                    return
                curr_q_id, is_closed = res[0], bool(res[1])

                now = time.time()
                p_name = st.session_state.participant_name
                if (now - st.session_state.get("last_hb", 0) > 15) or (st.session_state.get("last_hb_name") != p_name):
                    st.session_state["last_hb"] = now
                    st.session_state["last_hb_name"] = p_name
                    c_part.execute(
                        """INSERT INTO participants (survey_code, participant_id, participant_name, last_seen)
                           VALUES (?, ?, ?, ?)
                           ON CONFLICT(survey_code, participant_id) DO UPDATE SET
                           participant_name = excluded.participant_name,
                           last_seen = excluded.last_seen""",
                        (survey_code, st.session_state.participant_id, p_name, now),
                    )

                if not curr_q_id:
                    st.info("⏳ Bitte warten – der Administrator bereitet gerade die nächste Frage vor...")
                    st.write("**Schicke eine Live-Reaktion auf den Beamer:**")
                    rx_emojis = ["👏", "🔥", "😂", "🎉", "❤️"]
                    rx_cols = st.columns(len(rx_emojis))
                    for idx_e, em in enumerate(rx_emojis):
                        with rx_cols[idx_e]:
                            if st.button(em, key=f"rx_btn_{em}", use_container_width=True):
                                c_part.execute(
                                    "INSERT INTO reactions (survey_code, emoji, created_at) VALUES (?, ?, ?)",
                                    (survey_code, em, time.time()),
                                )
                    return

                if curr_q_id == -1:
                    st.success("🏆 Schau auf den Beamer – dort läuft gerade die Siegerehrung!")
                    return

                c_part.execute("SELECT q_type, q_text, options, correct_answer FROM questions WHERE id = ?", (curr_q_id,))
                q_row = c_part.fetchone()
                if not q_row:
                    return
                q_type, q_text, q_opts, q_corr = q_row[0], q_row[1], json.loads(q_row[2]), q_row[3]

                st.subheader(q_text)

                c_part.execute(
                    "SELECT answer, points FROM responses WHERE question_id = ? AND participant_id = ?",
                    (curr_q_id, st.session_state.participant_id),
                )
                existing = c_part.fetchone()

                if existing:
                    d_ans = existing[0]
                    if q_type == "Multiple-Choice":
                        d_map = get_mc_display_map(q_opts.get("choices", []))
                        d_ans = d_map.get(existing[0], existing[0])
                    st.success(f"✅ Deine Antwort wurde gesendet: **{d_ans}**")
                    st.caption("Schau auf den Beamer! Bei der nächsten Frage geht es hier automatisch weiter.")
                    return

                if is_closed:
                    st.warning("🔒 Diese Frage wurde vom Administrator bereits geschlossen. Warte auf die nächste Frage!")
                    return

                def save_answer(ans_val):
                    with db_cursor() as c_check:
                        c_check.execute("SELECT active_q_id, is_revealed FROM surveys WHERE code = ?", (survey_code,))
                        chk = c_check.fetchone()
                        if not chk or chk[0] != curr_q_id or bool(chk[1]):
                            st.warning("🔒 Zu spät! Die Frage wurde gerade geschlossen.")
                            st.rerun()
                            return

                        pts = calculate_points(q_type, ans_val, q_corr, q_opts)
                        c_check.execute(
                            """INSERT OR IGNORE INTO responses (question_id, participant_id, participant_name, answer, points)
                               VALUES (?, ?, ?, ?, ?)""",
                            (curr_q_id, st.session_state.participant_id, st.session_state.participant_name, str(ans_val), pts),
                        )
                    st.rerun()

                if q_type == "Multiple-Choice":
                    d_map = get_mc_display_map(q_opts.get("choices", []))
                    for orig_choice, disp_label in d_map.items():
                        if st.button(disp_label, use_container_width=True):
                            save_answer(orig_choice)

                elif q_type == "Wortwolke":
                    word = st.text_input("Dein Wort (1–2 Wörter):", max_chars=30)
                    if st.button("Absenden", type="primary", use_container_width=True) and word.strip():
                        save_answer(word.strip())

                elif q_type == "Schätzfrage (Skala)":
                    val = st.slider("Deine Schätzung:", min_value=int(q_opts["min"]), max_value=int(q_opts["max"]))
                    if st.button("Schätzung absenden", type="primary", use_container_width=True):
                        save_answer(val)

                elif q_type == "Offener Text":
                    txt = st.text_area("Deine Antwort:", max_chars=250)
                    if st.button("Antwort absenden", type="primary", use_container_width=True) and txt.strip():
                        save_answer(txt.strip())

        participant_view()
