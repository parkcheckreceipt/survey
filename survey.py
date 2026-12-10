import streamlit as st
import sqlite3
import random
import string
import json
import io
import qrcode
import pandas as pd
import matplotlib.pyplot as plt
from wordcloud import WordCloud

st.set_page_config(page_title="Klassen-Quiz & Umfrage", page_icon="📊", layout="wide")
DB_FILE = "quiz_daten.db"

def init_db():
    conn = sqlite3.connect(DB_FILE, check_same_thread=False)
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS rooms (
                    code TEXT PRIMARY KEY,
                    active_q_id INTEGER
                )''')
    c.execute('''CREATE TABLE IF NOT EXISTS questions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    room_code TEXT,
                    q_type TEXT,
                    q_text TEXT,
                    options TEXT
                )''')
    c.execute('''CREATE TABLE IF NOT EXISTS responses (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    question_id INTEGER,
                    student_id TEXT,
                    answer TEXT
                )''')
    conn.commit()
    return conn

conn = init_db()

def generate_room_code():
    return ''.join(random.choices(string.digits, k=4))

def generate_qr(url):
    qr = qrcode.QRCode(box_size=8, border=2)
    qr.add_data(url)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()

if "student_id" not in st.session_state:
    st.session_state.student_id = ''.join(random.choices(string.ascii_letters + string.digits, k=12))

host_code = str(st.query_params["host"]).strip() if "host" in st.query_params else None

# 1. BEAMER / ADMIN-ANSICHT (HOST)
if host_code:
    c = conn.cursor()
    c.execute("SELECT active_q_id FROM rooms WHERE code = ?", (host_code,))
    room = c.fetchone()
    
    if not room:
        st.error("Dieser Raum existiert nicht (mehr).")
        if st.button("Zurück zur Startseite"):
            st.query_params.clear()
            st.rerun()
        st.stop()

    active_q_id = room[0]

    with st.sidebar:
        st.header(f"🔑 Raum-Code: {host_code}")
        base_url = st.text_input("Deine App-URL (für QR-Code):", value="https://streamlit.app")
        join_url = f"{base_url.rstrip('/')}/?room={host_code}"
        st.image(generate_qr(join_url), caption="Klasse scannt diesen Code")
        st.code(join_url, language=None)
        
        st.divider()
        st.subheader("➕ Neue Frage starten")
        q_type = st.selectbox("Fragetyp", [
            "Multiple-Choice", 
            "Wortwolke", 
            "Schätzfrage (Skala)", 
            "Offener Text"
        ])
        q_text = st.text_input("Deine Frage:")
        
        options_data = {}
        if q_type == "Multiple-Choice":
            opts_raw = st.text_area("Antwortmöglichkeiten (eine pro Zeile):", "Ja\nNein\nVielleicht")
            options_data = {"choices": [o.strip() for o in opts_raw.split("\n") if o.strip()]}
        elif q_type == "Schätzfrage (Skala)":
            col1, col2 = st.columns(2)
            min_v = col1.number_input("Minimum", value=0)
            max_v = col2.number_input("Maximum", value=100)
            options_data = {"min": min_v, "max": max_v}

        if st.button("🚀 Frage live schalten", type="primary", use_container_width=True):
            if q_text:
                c.execute("INSERT INTO questions (room_code, q_type, q_text, options) VALUES (?, ?, ?, ?)",
                          (host_code, q_type, q_text, json.dumps(options_data)))
                new_q_id = c.lastrowid
                c.execute("UPDATE rooms SET active_q_id = ? WHERE code = ?", (new_q_id, host_code))
                conn.commit()
                st.rerun()
            else:
                st.warning("Bitte gib zuerst eine Frage ein.")

        st.divider()
        if st.button("⏸️ Pause / Warteraum zeigen", use_container_width=True):
            c.execute("UPDATE rooms SET active_q_id = NULL WHERE code = ?", (host_code,))
            conn.commit()
            st.rerun()
    if not active_q_id:
        st.title(f"Willkommen bei Umfrage `{host_code}` 👋")
        col1, col2 = st.columns([2, 1])
        with col1:
            st.markdown(f"""
            ### So machst du mit:
            1. Öffne am Smartphone oder Tablet: **{base_url}**
            2. Gib den Umfrage-Code **`{host_code}`** ein *(oder scanne den QR-Code)*
            3. Warte, bis die erste Frage erscheint!
            """)
        with col2:
            st.image(generate_qr(join_url), width=280)
    else:
        c.execute("SELECT q_type, q_text, options FROM questions WHERE id = ?", (active_q_id,))
        q_row = c.fetchone()
        q_type, q_text, q_opts = q_row[0], q_row[1], json.loads(q_row[2])

        st.title(f"❓ {q_text}")
        st.caption(f"Raum-Code: {host_code} | Typ: {q_type}")

        @st.fragment(run_every="2s")
        def show_live_results():
            c_live = conn.cursor()
            c_live.execute("SELECT answer FROM responses WHERE question_id = ?", (active_q_id,))
            answers = [r[0] for r in c_live.fetchall()]
            st.metric("Eingegangene Antworten", len(answers))
            
            if not answers:
                st.info("Warte auf Antworten der Klasse...")
                return

            if q_type == "Multiple-Choice":
                counts = {choice: answers.count(choice) for choice in q_opts.get("choices", [])}
                df = pd.DataFrame(list(counts.items()), columns=["Antwort", "Stimmen"])
                st.bar_chart(df.set_index("Antwort"), height=400)

            elif q_type == "Wortwolke":
                text = " ".join(answers)
                wc = WordCloud(width=900, height=450, background_color="white", colormap="viridis").generate(text)
                fig, ax = plt.subplots(figsize=(10, 5))
                ax.imshow(wc, interpolation='bilinear')
                ax.axis("off")
                st.pyplot(fig)
                plt.close(fig)

            elif q_type == "Schätzfrage (Skala)":
                nums = [float(a) for a in answers]
                avg = sum(nums) / len(nums)
                st.subheader(f"📊 Durchschnitt der Klasse: **{avg:.1f}**")
                df = pd.DataFrame(nums, columns=["Schätzung"])
                st.bar_chart(df["Schätzung"].value_counts().sort_index(), height=350)

            elif q_type == "Offener Text":
                cols = st.columns(3)
                for idx, ans in enumerate(reversed(answers)):
                    with cols[idx % 3]:
                        st.info(ans)

        show_live_results()

# 2. Teilnehmer-ANSICHT & STARTSEITE
else:
    room_code = str(st.query_params["room"]).strip() if "room" in st.query_params else None

    if not room_code:
        st.title("📊 Umfrage")
        col1, col2 = st.columns(2)
        with col1:
            st.subheader("🎓 Teilnehmer")
            code_input = st.text_input("4-stelliger Code:", max_chars=4, placeholder="z.B. 4829")
            if st.button("Umfrage beitreten", type="primary", use_container_width=True):
                c = conn.cursor()
                c.execute("SELECT code FROM rooms WHERE code = ?", (code_input.strip(),))
                if c.fetchone():
                    st.query_params["room"] = code_input.strip()
                    st.rerun()
                else:
                    st.error("Raum-Code nicht gefunden.")

        with col2:
            st.subheader("👩‍🏫 Administrator")
            st.write("Starte eine neue Umfrage (für Beamer-Ansicht).")
            if st.button("Neue Umfrage erstellen", use_container_width=True):
                new_code = generate_room_code()
                c = conn.cursor()
                c.execute("INSERT INTO rooms (code, active_q_id) VALUES (?, NULL)", (new_code,))
                conn.commit()
                st.query_params["host"] = new_code
                st.rerun()

    else:
        c = conn.cursor()
        c.execute("SELECT active_q_id FROM rooms WHERE code = ?", (room_code,))
        room = c.fetchone()

        if not room:
            st.error("Diese Umfrage existiert nicht mehr.")
            if st.button("Zurück"):
                st.query_params.clear()
                st.rerun()
            st.stop()

        st.caption(f"Verbunden mit Umfrage: **{room_code}**")

        @st.fragment(run_every="2s")
        def student_view():
            c_stu = conn.cursor()
            c_stu.execute("SELECT active_q_id FROM rooms WHERE code = ?", (room_code,))
            curr_q_id = c_stu.fetchone()[0]

            if not curr_q_id:
                st.info("⏳ Bitte warten – Admin bereitet gerade die nächste Frage vor...")
                return

            c_stu.execute("SELECT q_type, q_text, options FROM questions WHERE id = ?", (curr_q_id,))
            q_row = c_stu.fetchone()
            q_type, q_text, q_opts = q_row[0], q_row[1], json.loads(q_row[2])

            st.subheader(q_text)

            c_stu.execute("SELECT answer FROM responses WHERE question_id = ? AND student_id = ?",
                          (curr_q_id, st.session_state.student_id))
            existing = c_stu.fetchone()

            if existing:
                st.success(f"✅ Deine Antwort wurde gesendet: **{existing[0]}**")
                st.caption("Schau jetzt auf den Grossbildschirm! Die Seite aktualisiert sich bei der nächsten Frage automatisch.")
                return

            if q_type == "Multiple-Choice":
                for choice in q_opts.get("choices", []):
                    if st.button(choice, use_container_width=True):
                        c_stu.execute("INSERT INTO responses (question_id, student_id, answer) VALUES (?, ?, ?)",
                                      (curr_q_id, st.session_state.student_id, choice))
                        conn.commit()
                        st.rerun()

            elif q_type == "Wortwolke":
                word = st.text_input("Dein Wort (1–2 Wörter):", max_chars=30)
                if st.button("Absenden", type="primary", use_container_width=True) and word.strip():
                    c_stu.execute("INSERT INTO responses (question_id, student_id, answer) VALUES (?, ?, ?)",
                                  (curr_q_id, st.session_state.student_id, word.strip()))
                    conn.commit()
                    st.rerun()

            elif q_type == "Schätzfrage (Skala)":
                val = st.slider("Deine Schätzung:", min_value=int(q_opts["min"]), max_value=int(q_opts["max"]))
                if st.button("Schätzung absenden", type="primary", use_container_width=True):
                    c_stu.execute("INSERT INTO responses (question_id, student_id, answer) VALUES (?, ?, ?)",
                                  (curr_q_id, st.session_state.student_id, str(val)))
                    conn.commit()
                    st.rerun()

            elif q_type == "Offener Text":
                txt = st.text_area("Deine Antwort:", max_chars=250)
                if st.button("Antwort absenden", type="primary", use_container_width=True) and txt.strip():
                    c_stu.execute("INSERT INTO responses (question_id, student_id, answer) VALUES (?, ?, ?)",
                                  (curr_q_id, st.session_state.student_id, txt.strip()))
                    conn.commit()
                    st.rerun()

        student_view()
