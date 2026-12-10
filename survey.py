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
from pypdf import PdfReader
from openpyxl.worksheet.datavalidation import DataValidation

st.set_page_config(page_title="Live-Umfrage", page_icon="📊", layout="wide")
DB_FILE = "umfrage_daten.db"

def init_db():
    conn = sqlite3.connect(DB_FILE, check_same_thread=False)
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS surveys (
                    code TEXT PRIMARY KEY,
                    active_q_id INTEGER
                )''')
    c.execute('''CREATE TABLE IF NOT EXISTS questions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    survey_code TEXT,
                    q_type TEXT,
                    q_text TEXT,
                    options TEXT
                )''')
    c.execute('''CREATE TABLE IF NOT EXISTS responses (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    question_id INTEGER,
                    participant_id TEXT,
                    answer TEXT
                )''')
    try:
        c.execute("ALTER TABLE questions ADD COLUMN is_done INTEGER DEFAULT 0")
    except Exception:
        pass
    conn.commit()
    return conn

conn = init_db()

def generate_survey_code():
    return ''.join(random.choices(string.digits, k=4))

def generate_qr(url):
    qr = qrcode.QRCode(box_size=8, border=2)
    qr.add_data(url)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()

if "participant_id" not in st.session_state:
    st.session_state.participant_id = ''.join(random.choices(string.ascii_letters + string.digits, k=12))

admin_code = str(st.query_params["admin"]).strip() if "admin" in st.query_params else None

# 1. ADMINISTRATOR-ANSICHT (PRÄSENTATIONSBILDSCHIRM)
if admin_code:
    c = conn.cursor()
    c.execute("SELECT active_q_id FROM surveys WHERE code = ?", (admin_code,))
    survey = c.fetchone()
    
    if not survey:
        st.error("Diese Umfrage existiert nicht (mehr).")
        if st.button("Zurück zur Startseite"):
            st.query_params.clear()
            st.rerun()
        st.stop()

    active_q_id = survey[0]

    with st.sidebar:
        st.header(f"🔑 Umfrage-Code: {admin_code}")
        host_header = st.context.headers.get("Host", "survey-j2xtiagyye3rowvxrwpkt.streamlit.app")
        detected_url = f"https://{host_header}"
        base_url = st.text_input("App-URL (für QR-Code):", value=detected_url)
        join_url = f"{base_url.rstrip('/')}/?code={admin_code}"
        st.image(generate_qr(join_url), caption="Teilnehmer scannen diesen Code")
        st.code(join_url, language=None)
        
        st.divider()
        st.subheader("➕ Neue Frage starten")
        q_type = st.selectbox("Fragetyp", [
            "Multiple-Choice", 
            "Wortwolke", 
            "Schätzfrage (Skala)", 
            "Offener Text"
        ])
        q_text = st.text_input("Frage:")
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
                c.execute("INSERT INTO questions (survey_code, q_type, q_text, options, is_done) VALUES (?, ?, ?, ?, 0)",
                          (admin_code, q_type, q_text, json.dumps(options_data)))
                new_q_id = c.lastrowid
                c.execute("UPDATE surveys SET active_q_id = ? WHERE code = ?", (new_q_id, admin_code))
                conn.commit()
                st.rerun()
            else:
                st.warning("Bitte gib zuerst eine Frage ein.")

        st.divider()
        if st.button("⏸️ Pause / Warteraum zeigen", use_container_width=True):
            c.execute("UPDATE surveys SET active_q_id = NULL WHERE code = ?", (admin_code,))
            conn.commit()
            st.rerun()

        st.divider()
        st.subheader("📂 Fragen aus Excel importieren")

        # 1. Excel-Vorlage inklusive Dropdown-Menü in Spalte A erzeugen
        sample_df = pd.DataFrame([
            {"Typ": "MC", "Frage": "Wie hat euch der Einstieg gefallen?", "Optionen": "Super, Gut, Geht so"},
            {"Typ": "WOLKE", "Frage": "Welches Wort fällt euch spontan ein?", "Optionen": ""},
            {"Typ": "SKALA", "Frage": "Wie viele Personen sind heute hier?", "Optionen": "0, 200"},
            {"Typ": "TEXT", "Frage": "Was wünscht ihr euch für das nächste Mal?", "Optionen": ""}
        ])
        excel_buf = io.BytesIO()
        with pd.ExcelWriter(excel_buf, engine="openpyxl") as writer:
            sample_df.to_excel(writer, index=False, sheet_name="Fragen")
            ws = writer.sheets["Fragen"]
            
            # Spaltenbreiten angenehmer einstellen
            ws.column_dimensions["A"].width = 14
            ws.column_dimensions["B"].width = 45
            ws.column_dimensions["C"].width = 35
            
            # Dropdown für Spalte A (Zeile 2 bis 100) hinzufügen
            dv = DataValidation(type="list", formula1='"MC,WOLKE,SKALA,TEXT"', allow_blank=True)
            dv.error = "Bitte wähle MC, WOLKE, SKALA oder TEXT aus der Liste."
            dv.errorTitle = "Ungültiger Fragetyp"
            ws.add_data_validation(dv)
            dv.add("A2:A100")

        st.download_button(
            label="📥 Excel-Vorlage herunterladen",
            data=excel_buf.getvalue(),
            file_name="umfrage_vorlage.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            use_container_width=True
        )

        st.download_button(
            label="📥 Excel-Vorlage herunterladen",
            data=excel_buf.getvalue(),
            file_name="umfrage_vorlage.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            use_container_width=True
        )

        # 2. Excel-Datei hochladen & einlesen
        uploaded_file = st.file_uploader("Ausgefüllte Excel-Datei (.xlsx)", type=["xlsx", "xls"])
        if uploaded_file and st.button("📤 Excel einlesen", use_container_width=True):
            df_in = pd.read_excel(uploaded_file)
            imported_count = 0
            for _, row in df_in.iterrows():
                if pd.isna(row.iloc[0]) or pd.isna(row.iloc[1]):
                    continue
                t_raw = str(row.iloc[0]).strip().upper()
                q_txt = str(row.iloc[1]).strip()
                opt_raw = str(row.iloc[2]).strip() if len(row) > 2 and not pd.isna(row.iloc[2]) else ""

                if t_raw == "MC" and opt_raw:
                    choices = [x.strip() for x in opt_raw.split(",") if x.strip()]
                    c.execute("INSERT INTO questions (survey_code, q_type, q_text, options, is_done) VALUES (?, ?, ?, ?, 0)",
                              (admin_code, "Multiple-Choice", q_txt, json.dumps({"choices": choices})))
                    imported_count += 1
                elif t_raw == "WOLKE":
                    c.execute("INSERT INTO questions (survey_code, q_type, q_text, options, is_done) VALUES (?, ?, ?, ?, 0)",
                              (admin_code, "Wortwolke", q_txt, json.dumps({})))
                    imported_count += 1
                elif t_raw == "SKALA":
                    bounds = [int(float(x.strip())) for x in opt_raw.split(",")] if opt_raw else [0, 100]
                    c.execute("INSERT INTO questions (survey_code, q_type, q_text, options, is_done) VALUES (?, ?, ?, ?, 0)",
                              (admin_code, "Schätzfrage (Skala)", q_txt, json.dumps({"min": bounds[0], "max": bounds[1]})))
                    imported_count += 1
                elif t_raw == "TEXT":
                    c.execute("INSERT INTO questions (survey_code, q_type, q_text, options, is_done) VALUES (?, ?, ?, ?, 0)",
                              (admin_code, "Offener Text", q_txt, json.dumps({})))
                    imported_count += 1
            conn.commit()
            st.success(f"{imported_count} Fragen aus Excel importiert!")
            st.rerun()

        c.execute("SELECT id, q_type, q_text FROM questions WHERE survey_code = ? ORDER BY id ASC", (admin_code,))
        all_qs = c.fetchall()
        if all_qs:
            st.divider()
            st.subheader("📋 Vorbereitete Fragen")
            for q_id, qt, qtxt in all_qs:
                col_q, col_del = st.columns([5, 1])
                with col_q:
                    btn_label = f"▶️ {qtxt[:22]}..." if len(qtxt) > 22 else f"▶️ {qtxt}"
                    if q_id == active_q_id:
                        btn_label = f"🟢 {qtxt[:20]}..."
                    if st.button(btn_label, key=f"q_btn_{q_id}", use_container_width=True):
                        c.execute("UPDATE surveys SET active_q_id = ? WHERE code = ?", (q_id, admin_code))
                        conn.commit()
                        st.rerun()
                with col_del:
                    if st.button("🗑️", key=f"del_q_{q_id}", help="Frage löschen"):
                        if q_id == active_q_id:
                            c.execute("UPDATE surveys SET active_q_id = NULL WHERE code = ?", (admin_code,))
                        c.execute("DELETE FROM responses WHERE question_id = ?", (q_id,))
                        c.execute("DELETE FROM questions WHERE id = ?", (q_id,))
                        conn.commit()
                        st.rerun()

            if st.button("🧹 Alle Fragen löschen", use_container_width=True):
                c.execute("UPDATE surveys SET active_q_id = NULL WHERE code = ?", (admin_code,))
                c.execute("DELETE FROM responses WHERE question_id IN (SELECT id FROM questions WHERE survey_code = ?)", (admin_code,))
                c.execute("DELETE FROM questions WHERE survey_code = ?", (admin_code,))
                conn.commit()
                st.rerun()

    if not active_q_id:
        st.title(f"Willkommen zur Umfrage `{admin_code}` 👋")
        col1, col2 = st.columns([2, 1])
        with col1:
            st.markdown(f"""
            ### So nimmst du teil:
            1. Öffne am Smartphone oder Tablet: **{base_url}**
            2. Gib den Umfrage-Code **`{admin_code}`** ein *(oder scanne den QR-Code)*
            3. Warte, bis die erste Frage erscheint!
            """)
        with col2:
            st.image(generate_qr(join_url), width=280)
    else:
        c.execute("SELECT q_type, q_text, options FROM questions WHERE id = ?", (active_q_id,))
        q_row = c.fetchone()
        q_type, q_text, q_opts = q_row[0], q_row[1], json.loads(q_row[2])

        st.title(f"❓ {q_text}")
        st.caption(f"Umfrage-Code: {admin_code} | Typ: {q_type}")

        @st.fragment(run_every="2s")
        def show_live_results():
            c_live = conn.cursor()
            c_live.execute("SELECT answer FROM responses WHERE question_id = ?", (active_q_id,))
            answers = [r[0] for r in c_live.fetchall()]
            st.metric("Eingegangene Antworten", len(answers))
            
            if not answers:
                st.info("Warte auf Antworten der Teilnehmer...")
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
                st.subheader(f"📊 Durchschnitt: **{avg:.1f}**")
                df = pd.DataFrame(nums, columns=["Schätzung"])
                st.bar_chart(df["Schätzung"].value_counts().sort_index(), height=350)

            elif q_type == "Offener Text":
                cols = st.columns(3)
                for idx, ans in enumerate(reversed(answers)):
                    with cols[idx % 3]:
                        st.info(ans)

        show_live_results()

# 2. TEILNEHMER-ANSICHT & STARTSEITE
else:
    survey_code = str(st.query_params.get("code", "")).strip()
    
    survey_exists = False
    if survey_code:
        c = conn.cursor()
        c.execute("SELECT active_q_id FROM surveys WHERE code = ?", (survey_code,))
        if c.fetchone():
            survey_exists = True

    if not survey_exists:
        st.title("📊 Live-Umfrage")
        if survey_code:
            st.warning(f"Umfrage `{survey_code}` wurde nicht gefunden (evtl. wurde die App neu gestartet).")
            
        col1, col2 = st.columns(2)
        with col1:
            st.subheader("🙋 Für Teilnehmer")
            code_input = st.text_input("4-stelliger Umfrage-Code:", value=survey_code, max_chars=4, placeholder="z.B. 4829")
            if st.button("Teilnehmen", type="primary", use_container_width=True):
                c = conn.cursor()
                c.execute("SELECT code FROM surveys WHERE code = ?", (code_input.strip(),))
                if c.fetchone():
                    st.query_params["code"] = code_input.strip()
                    st.rerun()
                else:
                    st.error("Umfrage-Code nicht gefunden.")

        with col2:
            st.subheader("⚙️ Für Administratoren")
            st.write("Starte eine neue Umfrage für deinen Präsentationsbildschirm.")
            if st.button("Neue Umfrage erstellen", use_container_width=True):
                new_code = generate_survey_code()
                c = conn.cursor()
                c.execute("INSERT INTO surveys (code, active_q_id) VALUES (?, NULL)", (new_code,))
                conn.commit()
                st.query_params["admin"] = new_code
                st.rerun()

    else:
        st.caption(f"Verbunden mit Umfrage: **{survey_code}**")

        @st.fragment(run_every="2s")
        def participant_view():
            c_part = conn.cursor()
            c_part.execute("SELECT active_q_id FROM surveys WHERE code = ?", (survey_code,))
            res = c_part.fetchone()
            if not res:
                st.error("Die Umfrage wurde beendet.")
                return
            curr_q_id = res[0]

            if not curr_q_id:
                st.info("⏳ Bitte warten – der Administrator bereitet gerade die nächste Frage vor...")
                return

            c_part.execute("SELECT q_type, q_text, options FROM questions WHERE id = ?", (curr_q_id,))
            q_row = c_part.fetchone()
            q_type, q_text, q_opts = q_row[0], q_row[1], json.loads(q_row[2])

            st.subheader(q_text)

            c_part.execute("SELECT answer FROM responses WHERE question_id = ? AND participant_id = ?",
                           (curr_q_id, st.session_state.participant_id))
            existing = c_part.fetchone()

            if existing:
                st.success(f"✅ Deine Antwort wurde gesendet: **{existing[0]}**")
                st.caption("Schau jetzt auf den Präsentationsbildschirm! Die Seite aktualisiert sich bei der nächsten Frage automatisch.")
                return

            if q_type == "Multiple-Choice":
                for choice in q_opts.get("choices", []):
                    if st.button(choice, use_container_width=True):
                        c_part.execute("INSERT INTO responses (question_id, participant_id, answer) VALUES (?, ?, ?)",
                                       (curr_q_id, st.session_state.participant_id, choice))
                        conn.commit()
                        st.rerun()

            elif q_type == "Wortwolke":
                word = st.text_input("Dein Wort (1–2 Wörter):", max_chars=30)
                if st.button("Absenden", type="primary", use_container_width=True) and word.strip():
                    c_part.execute("INSERT INTO responses (question_id, participant_id, answer) VALUES (?, ?, ?)",
                                   (curr_q_id, st.session_state.participant_id, word.strip()))
                    conn.commit()
                    st.rerun()

            elif q_type == "Schätzfrage (Skala)":
                val = st.slider("Deine Schätzung:", min_value=int(q_opts["min"]), max_value=int(q_opts["max"]))
                if st.button("Schätzung absenden", type="primary", use_container_width=True):
                    c_part.execute("INSERT INTO responses (question_id, participant_id, answer) VALUES (?, ?, ?)",
                                   (curr_q_id, st.session_state.participant_id, str(val)))
                    conn.commit()
                    st.rerun()

            elif q_type == "Offener Text":
                txt = st.text_area("Deine Antwort:", max_chars=250)
                if st.button("Antwort absenden", type="primary", use_container_width=True) and txt.strip():
                    c_part.execute("INSERT INTO responses (question_id, participant_id, answer) VALUES (?, ?, ?)",
                                   (curr_q_id, st.session_state.participant_id, txt.strip()))
                    conn.commit()
                    st.rerun()

        participant_view()
