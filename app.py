import os
from flask import Flask, render_template, request, redirect, url_for, session, flash, send_from_directory
import pymysql
import pymysql.cursors
from dotenv import load_dotenv
import requests
from flask import request, jsonify
from zoneinfo import ZoneInfo
from datetime import datetime, date
from uuid import uuid4
from werkzeug.utils import secure_filename
from supabase import create_client



MAINTENANCE_MODE = False
load_dotenv()

app = Flask(__name__)
# Give the study materials its own unique config key
app.config['STUDY_MATERIALS_FOLDER'] = 'static/uploads/study_materials'
app.secret_key = os.getenv("SECRET_KEY")

# Keep your original upload folder for other features
app.config['UPLOAD_FOLDER'] = os.path.join(os.path.abspath(os.path.dirname(__file__)), 'uploads')

RAZORPAY_KEY_ID = os.getenv("RAZORPAY_KEY_ID", "").strip()
RAZORPAY_KEY_SECRET = os.getenv("RAZORPAY_KEY_SECRET", "").strip()

razorpay_client = (
    razorpay.Client(auth=(RAZORPAY_KEY_ID, RAZORPAY_KEY_SECRET))
    if RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET
    else None
)


# Create both directories if they don't exist
os.makedirs(app.config['STUDY_MATERIALS_FOLDER'], exist_ok=True)
os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)

# =========================================================
# SUPABASE STORAGE — COURSE STUDY MATERIALS
# =========================================================
app.config["MAX_CONTENT_LENGTH"] = 50 * 1024 * 1024

SUPABASE_URL = os.getenv("SUPABASE_URL", "").strip()
SUPABASE_SECRET_KEY = os.getenv("SUPABASE_SECRET_KEY", "").strip()
SUPABASE_BUCKET = os.getenv("SUPABASE_BUCKET", "study-materials").strip()
_supabase_client = None

def get_supabase_client():
    global _supabase_client
    if not SUPABASE_URL or not SUPABASE_SECRET_KEY:
        return None
    if _supabase_client is None:
        _supabase_client = create_client(SUPABASE_URL, SUPABASE_SECRET_KEY)
    return _supabase_client

STUDY_MATERIAL_COURSES = {
    "CSP0101": "OOPS using JAVA",
    "CSP0102": "Data Structures",
    "CSL0109": "Design & Analysis of Complex Structures",
    "CSL0105": "Artificial Intelligence",
    "CSD0201": "Placement Readiness Program",
    "CSE0212[T]": "Deep Learning",
    "CSE0213": "Generative AI",
    "AP0201": "Aptitude & Reasoning",
    "CSL0203": "Python Programming"
}

def get_course_study_materials(course_code):
    conn = get_db_connection()
    if conn is None:
        app.logger.error("Database unavailable while loading study materials.")
        return []
    cursor = conn.cursor()
    try:
        cursor.execute("""
            SELECT id, course_code, title, description, original_filename, uploaded_at
            FROM study_materials
            WHERE course_code = %s
            ORDER BY uploaded_at DESC, id DESC
        """, (course_code,))
        return cursor.fetchall()
    except Exception:
        app.logger.exception("Could not load course study materials.")
        return []
    finally:
        cursor.close()
        conn.close()


# Database Connection Helper
def get_db_connection():
    try:
        conn = pymysql.connect(
    host=os.getenv("DB_HOST"),
    port=int(os.getenv("DB_PORT")),
    user=os.getenv("DB_USER"),
    password=os.getenv("DB_PASSWORD"),
    database=os.getenv("DB_NAME"),
    cursorclass=pymysql.cursors.DictCursor,
    autocommit=True,
)
        return conn
    except pymysql.MySQLError as e:
        print(f"Database Error: {e}")
        return None
def student_has_pending_dues(user_id):
    """
    Returns:
        True  -> student has pending dues
        False -> student has no pending dues
        None  -> unable to verify dues because of a DB error
    """
    conn = get_db_connection()

    if conn is None:
        return None

    cursor = conn.cursor()

    try:
        cursor.execute("""
            SELECT 1
            FROM fines
            WHERE user_id = %s
              AND LOWER(TRIM(status)) = 'pending'
            LIMIT 1
        """, (user_id,))

        return cursor.fetchone() is not None

    except Exception:
        app.logger.exception("Unable to check pending student dues")
        return None

    finally:
        cursor.close()
        conn.close()
# --- AUTHENTICATION MODULE ---
@app.context_processor
def inject_pending_dues_status():
    has_pending_dues = False

    if session.get('role') == 'student' and session.get('user_id'):
        has_pending_dues = (
            student_has_pending_dues(session['user_id']) is True
        )

    return {'has_pending_dues': has_pending_dues}

@app.route('/', methods=['GET', 'POST'])
@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = request.form['username']
        password = request.form['password']

        conn = get_db_connection()

        if conn is None:
            flash("Database Connection failed!", "danger")
            return redirect(url_for("login"))

        cursor = conn.cursor()

        cursor.execute(
            "SELECT * FROM users WHERE username = %s AND password = %s",
            (username, password)
        )

        user = cursor.fetchone()
        cursor.close()
        conn.close()

        if user:

            user_role = user.get('role', 'student')

            # Maintenance Mode Lock
            if MAINTENANCE_MODE and user_role != 'admin':
                session.clear()

                return render_template(
                    'login.html',
                    maintenance=True
                ), 503

            # Create login session
            session['user_id'] = user['id']
            session['name'] = user['name']
            session['role'] = user_role

            if user_role == 'admin':
                return redirect(url_for('admin_portal'))
            else:
                return redirect(url_for('home'))

        else:
            flash('Invalid Username or Password!', 'danger')

    return render_template('login.html')

@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('login'))

# --- STUDENT MODULE ---
@app.route('/change-password', methods=['GET', 'POST'])
def change_password():
    if request.method == 'POST':
        username = request.form['username']
        old_password = request.form['old_password']
        new_password = request.form['new_password']
        confirm_password = request.form['confirm_password']

        # 1. Check if new passwords match
        if new_password != confirm_password:
            flash('New Password and Confirm Password do not match!', 'danger')
            return redirect(url_for('change_password'))

        if old_password == new_password:
            flash('New password cannot be the same as your old password!', 'danger')
            return redirect(url_for('change_password'))

        conn = get_db_connection()
        if conn is None:
            flash("Database Connection failed!", "danger")
            return redirect(url_for("change_password"))
            
        cursor = conn.cursor()
        cursor.execute("SELECT id, password, last_password_change FROM users WHERE username = %s", (username,))
        user = cursor.fetchone()

        # 2. Verify User and Old Password
        if not user:
            cursor.close()
            conn.close()
            flash('Username not found!', 'danger')
            return redirect(url_for('change_password'))

        if old_password != user['password']:
            cursor.close()
            conn.close()
            flash('Incorrect Old Password!', 'danger')
            return redirect(url_for('change_password'))

        # 3. Enforce 30-Day (1 Month) Restriction
        last_change = user['last_password_change']
        if last_change:
            days_since_change = (datetime.now() - last_change).days
            if days_since_change < 30:
                days_left = 30 - days_since_change
                cursor.close()
                conn.close()
                flash(f'Password change restricted! You can change your password again in {days_left} day(s).', 'danger')
                return redirect(url_for('change_password'))

        # 4. Update Password and Timestamp
        cursor.execute("""
            UPDATE users 
            SET password = %s, last_password_change = %s 
            WHERE id = %s
        """, (new_password, datetime.now(), user['id']))
        
        conn.commit()
        cursor.close()
        conn.close()

        flash('Password successfully changed! Please log in with your new password.', 'success')
        return redirect(url_for('login'))

    return render_template('change_password.html')

@app.route('/need-help')
def need_help():
    return render_template('need_help.html')
@app.route("/home")
def home():

    if 'user_id' not in session or session['role'] != 'student':
        return redirect(url_for('login'))

    student_id = session['user_id']

    conn = get_db_connection()

    if conn is None:
        flash("Database Connection Failed!", "danger")
        return redirect(url_for('login'))

    cursor = conn.cursor()


    # =====================================================
    # 1. PHASE-1 ATTENDANCE
    # =====================================================

    cursor.execute("""
        SELECT
            COUNT(*) AS total,
            SUM(status = 'P') AS present
        FROM attendance_phase1
        WHERE student_id = %s
    """, (student_id,))

    attendance_data = cursor.fetchone()

    total = attendance_data["total"] or 0
    present = attendance_data["present"] or 0

    attendance = (
        round((present / total) * 100)
        if total > 0
        else 0
    )


    # =====================================================
    # 2. PHASE-2 ATTENDANCE
    # Used for Tournament Eligibility
    # =====================================================

    # 1. PHASE-2 ATTENDANCE
    cursor.execute("""
        SELECT
            COUNT(*) AS total,
            COALESCE(SUM(status = 'P'), 0) AS present
        FROM phase2_attendance
        WHERE student_id = %s
    """, (student_id,))

    attendance_data = cursor.fetchone()

    total = attendance_data["total"] or 0
    present = attendance_data["present"] or 0

    phase2_attendance = (
        round((present / total) * 100)
        if total > 0 else 0
    )

    # Keep backward compatibility with existing template variables
    attendance = phase2_attendance


    # =====================================================
    # 3. TOTAL ASSIGNMENTS
    # =====================================================

    cursor.execute("""
        SELECT COUNT(*) AS total
        FROM assignments
    """)

    assignments = cursor.fetchone()["total"] or 0


    # =====================================================
    # 4. INTERNAL MARKS
    # =====================================================

    # 3. PHASE-2 INTERNAL MARKS
    cursor.execute("""
        SELECT COUNT(*) AS total
        FROM phase2_marks
        WHERE student_id = %s
    """, (student_id,))

    marks = cursor.fetchone()["total"] or 0


    # =====================================================
    # 5. TOURNAMENTS ENROLLED
    # =====================================================

    cursor.execute("""
        SELECT COUNT(*) AS total_enrolled
        FROM tournament_registrations
        WHERE student_id = %s
          AND registration_status = 'Registered'
    """, (student_id,))

    tournament_enrolled_data = cursor.fetchone()

    total_tournaments = (
        tournament_enrolled_data["total_enrolled"]
        or 0
    )


    # =====================================================
    # 6. TOURNAMENTS WON
    # =====================================================

    cursor.execute("""
        SELECT COUNT(*) AS total_won
        FROM tournament_registrations
        WHERE student_id = %s
          AND registration_status = 'Registered'
          AND result = 'Winner'
    """, (student_id,))

    tournament_won_data = cursor.fetchone()

    tournaments_won = (
        tournament_won_data["total_won"]
        or 0
    )


    # =====================================================
    # 7. TOURNAMENT WIN RATE
    # =====================================================

    if total_tournaments > 0:

        tournament_win_rate = round(
            (tournaments_won / total_tournaments) * 100,
            1
        )

    else:

        tournament_win_rate = 0


    # =====================================================
    # 8. UPCOMING TOURNAMENT
    #
    # Only show tournaments whose:
    # - tournament date has not passed
    # - registration deadline has not passed
    #
    # TIME_FORMAT is used because MySQL TIME fields can
    # arrive in Python as datetime.timedelta.
    # =====================================================

    cursor.execute("""
        SELECT
            t.*,

            TIME_FORMAT(
                t.start_time,
                '%%h:%%i %%p'
            ) AS formatted_start_time,

            DATE_FORMAT(
                t.registration_deadline,
                '%%d %%b %%Y, %%h:%%i %%p'
            ) AS formatted_registration_deadline

        FROM tournaments t

        WHERE t.tournament_date >= CURDATE()

          AND t.registration_deadline > NOW()

        ORDER BY
            t.tournament_date ASC,
            t.start_time ASC

        LIMIT 1
    """)

    upcoming_tournaments = cursor.fetchall()
    
# =====================================================
# 9. PHASE-2 TIMETABLE
# =====================================================

    
    
# =====================================================
# TODAY'S PHASE-2 TIMETABLE
# =====================================================

    today_name = datetime.now(
        ZoneInfo("Asia/Kolkata")
    ).strftime("%A")

    cursor.execute("""
        SELECT
            id,
            day_name,
            slot_order,
            TIME_FORMAT(start_time, '%%h:%%i %%p') AS start_time,
            TIME_FORMAT(end_time, '%%h:%%i %%p') AS end_time,
            subject,
            course_code
        FROM phase2_timetable
        WHERE phase = %s
        AND day_name = %s
        ORDER BY slot_order
    """, ("Phase-2", today_name))

    today_timetable = cursor.fetchall()

    
# =====================================================
# RECENT ANNOUNCEMENTS FOR DASHBOARD
# =====================================================

    cursor.execute("""
        SELECT
            id,
            title,
            description,
            category,
            priority,
            published_at
        FROM announcements
        WHERE is_active = 1
        AND published_at <= NOW()
        AND (
            expires_at IS NULL
            OR expires_at >= NOW()
        )
        ORDER BY published_at DESC
        LIMIT 3
    """)

    recent_announcements = cursor.fetchall()


    # =====================================================
    # 9. CLOSE DATABASE
    # =====================================================

    cursor.close()
    conn.close()


    # =====================================================
    # 10. RENDER DASHBOARD
    # =====================================================

        
    return render_template(
        "home.html",

        attendance=phase2_attendance,
        phase2_attendance=phase2_attendance,

        assignments=assignments,
        marks=marks,

        total_tournaments=total_tournaments,
        tournaments_won=tournaments_won,
        tournament_win_rate=tournament_win_rate,

        upcoming_tournaments=upcoming_tournaments,
        today_name=today_name,
        today_timetable=today_timetable,
        recent_announcements=recent_announcements  

    )


@app.route('/attendance')
def student_attendance():
    if 'user_id' not in session or session['role'] != 'student':
        return redirect(url_for('login'))
    student_id = session['user_id']

    dues_status = student_has_pending_dues(student_id)

    if dues_status is None:
        flash("Unable to verify your dues. Please try again.", "danger")
        return redirect(url_for('home'))

    if dues_status:
        flash("Clear your dues first!", "warning")
        return redirect(url_for('fine'))

    student_id = session['user_id']
    conn = get_db_connection()
    if conn is None:
        flash("Database Connection Failed!", "danger")
        return redirect(url_for("login"))
    cursor = conn.cursor()

    # --- NEW DYNAMIC LOGIC STARTS HERE ---
    # URL se phase ki value pakdo (Agar koi value nahi hai toh default '1' mano)
    phase = request.args.get('phase', '1')

    # Phase ke hisaab se SQL query decide karo
    if phase == '2':
        query = "SELECT * FROM phase2_attendance WHERE student_id = %s ORDER BY attendance_date DESC"
    else:
        query = "SELECT * FROM attendance_phase1 WHERE student_id = %s ORDER BY attendance_date DESC"
    
    # Decide ki gayi query ko execute karo
    cursor.execute(query, (student_id,))
    # --- NEW DYNAMIC LOGIC ENDS HERE ---

    logs = cursor.fetchall()

    # Summary Calculations
    total_classes = len(logs)
    total_present = sum(1 for log in logs if log['status'] == 'P')
    total_absent = total_classes - total_present
    overall_percentage = round((total_present / total_classes * 100)) if total_classes > 0 else 0

    # Course-wise summary
    course_summary = {}
    for log in logs:
        code = log['course_code']
        if code not in course_summary:
            course_summary[code] = {'present': 0, 'absent': 0, 'total': 0}
        course_summary[code]['total'] += 1
        if log['status'] == 'P':
            course_summary[code]['present'] += 1
        else:
            course_summary[code]['absent'] += 1

    for code, stats in course_summary.items():
        stats['percentage'] = round((stats['present'] / stats['total']) * 100)

    cursor.close()
    conn.close()

    return render_template('student_attendance.html', 
                           total_classes=total_classes, total_present=total_present,
                           total_absent=total_absent, overall_percentage=overall_percentage,
                           course_summary=course_summary, logs=logs)
# =========================================================
# TOURNAMENT MODULE
# =========================================================
# =========================
# STUDENT LEADERBOARD
# =========================

LEADERBOARD_COURSES = {
    "CSE0212": {
        "name": "Deep Learning",
        "icon": "fa-brain",
        "theme": "blue"
    },
    "CSE0213": {
        "name": "Generative AI",
        "icon": "fa-robot",
        "theme": "purple"
    },
    "AP0201": {
        "name": "Aptitude and Reasoning",
        "icon": "fa-bolt",
        "theme": "gold"
    }
}


@app.route('/leaderboard')
def leaderboard():
    if 'user_id' not in session or session.get('role') != 'student':
        return redirect(url_for('login'))
    student_id = session['user_id']

    dues_status = student_has_pending_dues(student_id)

    if dues_status is None:
        flash("Unable to verify your dues. Please try again.", "danger")
        return redirect(url_for('home'))

    if dues_status:
        flash("Clear your dues first!", "warning")
        return redirect(url_for('fine'))

    return render_template(
        'leaderboard.html',
        courses=LEADERBOARD_COURSES
    )


@app.route('/leaderboard/<course_code>')
def course_leaderboard(course_code):
    if 'user_id' not in session or session.get('role') != 'student':
        return redirect(url_for('login'))
    student_id = session['user_id']

    dues_status = student_has_pending_dues(student_id)

    if dues_status is None:
        flash("Unable to verify your dues. Please try again.", "danger")
        return redirect(url_for('home'))

    if dues_status:
        flash("Clear your dues first!", "warning")
        return redirect(url_for('fine'))

    course_code = course_code.upper()

    if course_code not in LEADERBOARD_COURSES:
        flash("Invalid leaderboard course.", "warning")
        return redirect(url_for('leaderboard'))

    conn = get_db_connection()

    if conn is None:
        flash("Database connection failed.", "danger")
        return redirect(url_for('leaderboard'))

    cursor = conn.cursor()

    try:
        cursor.execute("""
            SELECT
                u.id AS student_id,
                u.name AS student_name,
                ls.score,
                ls.updated_at
            FROM leaderboard_scores ls
            JOIN users u ON u.id = ls.student_id
            WHERE ls.course_code = %s
              AND LOWER(u.role) = 'student'
            ORDER BY
                ls.score DESC,
                ls.updated_at ASC,
                u.name ASC
        """, (course_code,))

        results = cursor.fetchall()
        # Fetch all students who have claimed tournament rewards
        cursor.execute("""
            SELECT DISTINCT student_id
            FROM tournament_reward_winners
            WHERE is_winner = 1
            AND claimed_at IS NOT NULL
        """)

        champion_ids = {
            str(row['student_id'])
            for row in cursor.fetchall()
        }

        # Rank students in score order.
        # Equal scores receive the same rank.
        leaderboard_rows = []
        previous_score = None
        current_rank = 0

        for position, row in enumerate(results, start=1):
            score = float(row['score'])

            if previous_score is None or score < previous_score:
                current_rank = position

            leaderboard_rows.append({
                **row,
                'score': score,
                'rank': current_rank,
                'is_me': str(row['student_id']) == str(session['user_id']),
                'is_champion': str(row['student_id']) in champion_ids
            })

            previous_score = score

        my_rank = next(
            (
                row for row in leaderboard_rows
                if row['is_me']
            ),
            None
        )

        return render_template(
            'course_leaderboard.html',
            course=LEADERBOARD_COURSES[course_code],
            course_code=course_code,
            leaderboard=leaderboard_rows,
            my_rank=my_rank
        )

    except Exception:
        app.logger.exception("Failed to load course leaderboard")
        flash("Unable to load the leaderboard.", "danger")
        return redirect(url_for('leaderboard'))

    finally:
        cursor.close()
        conn.close()
@app.route('/tournaments')
def tournaments():

    if 'user_id' not in session or session['role'] != 'student':
        return redirect(url_for('login'))
    dues_status = student_has_pending_dues(session['user_id'])

    if dues_status is None:
        flash("Unable to verify your dues. Please try again.", "danger")
        return redirect(url_for('home'))

    if dues_status:
        flash("Clear your dues first!", "warning")
        return redirect(url_for('fine'))

    student_id = session['user_id']

    conn = get_db_connection()

    if conn is None:
        flash("Database Connection Failed!", "danger")
        return redirect(url_for('home'))

    cursor = conn.cursor()

    try:

        # -------------------------------------------------
        # Calculate student's Phase-2 attendance
        # -------------------------------------------------

        cursor.execute("""
            SELECT
                COUNT(*) AS total_classes,
                COALESCE(
                    SUM(
                        CASE
                            WHEN UPPER(status) = 'P'
                            THEN 1
                            ELSE 0
                        END
                    ), 0
                ) AS present_classes
            FROM phase2_attendance
            WHERE student_id = %s
        """, (student_id,))

        attendance_data = cursor.fetchone()

        total_classes = attendance_data['total_classes'] or 0
        present_classes = attendance_data['present_classes'] or 0

        if total_classes > 0:
            attendance_percentage = round(
                (present_classes / total_classes) * 100,
                2
            )
        else:
            attendance_percentage = 0


        # -------------------------------------------------
        # Fetch tournaments
        # -------------------------------------------------

        cursor.execute("""
    SELECT
        t.*,

        DATE_FORMAT(t.start_time, '%%h:%%i %%p')
            AS formatted_start_time,

        CASE
            WHEN t.registration_deadline > %s
            THEN 1
            ELSE 0
        END AS registration_open,

        CASE
            WHEN tr.registration_id IS NOT NULL
            THEN 1
            ELSE 0
        END AS already_registered

    FROM tournaments t

    LEFT JOIN tournament_registrations tr
        ON t.tournament_id = tr.tournament_id
        AND tr.student_id = %s
        AND tr.registration_status = 'Registered'

    WHERE t.status IN ('Upcoming', 'Ongoing')

    ORDER BY
        t.tournament_date ASC,
        t.start_time ASC
""", (
    datetime.now(),
    student_id
))

        tournament_list = cursor.fetchall()

        # Add attendance to every tournament
        for tournament in tournament_list:
            tournament['attendance_percentage'] = attendance_percentage


    except Exception as e:

        print("Tournament Error:", e)

        flash(
            "Unable to load tournaments.",
            "danger"
        )

        tournament_list = []

    finally:

        cursor.close()
        conn.close()


    return render_template(
        'tournament.html',
        tournaments=tournament_list
    )
@app.route(
    '/tournament/<int:tournament_id>/register',
    methods=['POST']
)
def register_tournament(tournament_id):

    if 'user_id' not in session or session['role'] != 'student':
        return redirect(url_for('login'))
    dues_status = student_has_pending_dues(session['user_id'])

    if dues_status is None:
        flash("Unable to verify your dues. Please try again.", "danger")
        return redirect(url_for('home'))

    if dues_status:
        flash("Clear your dues first!", "warning")
        return redirect(url_for('fine'))

    student_id = session['user_id']

    conn = get_db_connection()

    if conn is None:
        flash(
            "Database Connection Failed!",
            "danger"
        )
        return redirect(url_for('tournaments'))

    cursor = conn.cursor()

    try:

        # -------------------------------------------------
        # 1. Get tournament
        # -------------------------------------------------

        cursor.execute("""
            SELECT *
            FROM tournaments
            WHERE tournament_id = %s
        """, (tournament_id,))

        tournament = cursor.fetchone()

        if not tournament:

            flash(
                "Tournament not found.",
                "danger"
            )

            return redirect(url_for('tournaments'))


        # -------------------------------------------------
        # 2. Check tournament status
        # -------------------------------------------------

        if tournament['status'] not in ['Upcoming', 'Ongoing']:

            flash(
                "This tournament is not open for registration.",
                "warning"
            )

            return redirect(url_for('tournaments'))


        # -------------------------------------------------
        # 3. Check registration deadline
        # -------------------------------------------------

        current_time = datetime.now()

        if current_time > tournament['registration_deadline']:

            flash(
                "Registration deadline has expired.",
                "danger"
            )

            return redirect(url_for('tournaments'))


        # -------------------------------------------------
        # 4. Check duplicate registration
        # -------------------------------------------------

        cursor.execute("""
            SELECT registration_id
            FROM tournament_registrations
            WHERE tournament_id = %s
              AND student_id = %s
              AND registration_status = 'Registered'
        """, (
            tournament_id,
            student_id
        ))

        existing_registration = cursor.fetchone()

        if existing_registration:

            flash(
                "You are already registered for this tournament.",
                "info"
            )

            return redirect(url_for('tournaments'))


        # -------------------------------------------------
        # 5. Calculate Phase-2 Attendance
        # -------------------------------------------------

        cursor.execute("""
            SELECT
                COUNT(*) AS total_classes,

                COALESCE(
                    SUM(
                        CASE
                            WHEN UPPER(status) = 'P'
                            THEN 1
                            ELSE 0
                        END
                    ), 0
                ) AS present_classes

            FROM phase2_attendance

            WHERE student_id = %s
        """, (student_id,))

        attendance_data = cursor.fetchone()

        total_classes = attendance_data['total_classes'] or 0
        present_classes = attendance_data['present_classes'] or 0


        # -------------------------------------------------
        # 6. Calculate percentage
        # -------------------------------------------------

        if total_classes > 0:

            attendance_percentage = round(
                (present_classes / total_classes) * 100,
                2
            )

        else:

            attendance_percentage = 0


        # -------------------------------------------------
        # 7. Check 80% requirement
        # -------------------------------------------------

        if attendance_percentage < float(
            tournament['min_attendance']
        ):

            flash(
                f"Registration failed. "
                f"Your Phase-2 attendance is "
                f"{attendance_percentage}%. "
                f"Minimum required attendance is "
                f"{tournament['min_attendance']}%.",
                "danger"
            )

            return redirect(url_for('tournaments'))


        # -------------------------------------------------
        # 8. Register Student
        # -------------------------------------------------

        cursor.execute("""
            INSERT INTO tournament_registrations
            (
                tournament_id,
                student_id,
                attendance_percentage,
                registration_status
            )

            VALUES
            (
                %s,
                %s,
                %s,
                'Registered'
            )
        """, (
            tournament_id,
            student_id,
            attendance_percentage
        ))


        conn.commit()


        flash(
            f"Successfully registered for "
            f"{tournament['title']}!",
            "success"
        )


    except pymysql.IntegrityError:

        conn.rollback()

        flash(
            "You are already registered for this tournament.",
            "warning"
        )


    except Exception as e:

        conn.rollback()

        print(
            "Tournament Registration Error:",
            e
        )

        flash(
            "Something went wrong while registering.",
            "danger"
        )


    finally:

        cursor.close()
        conn.close()


    return redirect(url_for('tournaments'))

@app.route('/rewards')
def rewards():

    if 'user_id' not in session:
        return redirect(url_for('login'))

    if session.get('role') != 'student':
        return redirect(url_for('login'))

    student_id = session['user_id']

    conn = get_db_connection()
    cursor = conn.cursor()

    cursor.execute("""
        SELECT
            tr.reward_id,
            tr.tournament_id,
            t.title,
            tr.champion_title,
            tr.rp_points,
            tr.phase_coins,
            tr.certificate,
            tr.special_reward,

            CASE
                WHEN w.is_winner = 1 THEN 1
                ELSE 0
            END AS is_winner,

            w.claimed_at

        FROM tournament_rewards tr

        JOIN tournaments t
            ON tr.tournament_id = t.tournament_id

        LEFT JOIN tournament_reward_winners w
            ON w.tournament_id = tr.tournament_id
            AND w.student_id = %s

        ORDER BY tr.tournament_id
    """, (student_id,))

    rewards = cursor.fetchall()

    cursor.close()
    conn.close()

    return render_template(
        'rewards.html',
        rewards=rewards
    )



@app.route('/claim-reward/<int:tournament_id>', methods=['POST'])
def claim_reward(tournament_id):

    if 'user_id' not in session or session.get('role') != 'student':
        return redirect(url_for('login'))

    student_id = session['user_id']

    conn = get_db_connection()
    cursor = conn.cursor()

    try:
        # Start an explicit transaction because the connection
        # is configured with autocommit=True.
        conn.begin()

        # 1. Lock the winner record to prevent simultaneous claims.
        cursor.execute("""
            SELECT winner_id, claimed_at
            FROM tournament_reward_winners
            WHERE tournament_id = %s
              AND student_id = %s
              AND is_winner = 1
            FOR UPDATE
        """, (tournament_id, student_id))

        winner = cursor.fetchone()

        if not winner:
            raise Exception("You are not the winner of this tournament.")

        if winner['claimed_at'] is not None:
            raise Exception("You have already claimed this reward.")

        # 2. Get reward amounts from the database.
        cursor.execute("""
            SELECT rp_points, phase_coins, champion_title
            FROM tournament_rewards
            WHERE tournament_id = %s
        """, (tournament_id,))

        reward = cursor.fetchone()

        if not reward:
            raise Exception("Reward configuration not found.")

        rp_points = int(reward['rp_points'])
        phase_coins = int(reward['phase_coins'])

        if rp_points < 0 or phase_coins < 0:
            raise Exception("Invalid reward configuration.")

        winner_id = winner['winner_id']

        
        # 3. Ensure student profile exists.
        cursor.execute("""
            INSERT INTO student_profiles (student_id, rp_points)
            VALUES (%s, 0)
            ON DUPLICATE KEY UPDATE
                student_id = student_id
        """, (student_id,))

        # 4. Lock the student's profile balance.
        cursor.execute("""
            SELECT student_id
            FROM student_profiles
            WHERE student_id = %s
            FOR UPDATE
        """, (student_id,))

        profile = cursor.fetchone()

        if not profile:
            raise Exception("Student profile not found.")


        # 4. Credit RP points.
        cursor.execute("""
            UPDATE student_profiles
            SET rp_points = COALESCE(rp_points, 0) + %s
            WHERE student_id = %s
        """, (rp_points, student_id))

        # 5. Record RP transaction.
        cursor.execute("""
            INSERT INTO rp_transactions
                (student_id, points, transaction_type,
                 reference_id, description)
            VALUES (%s, %s, 'bonus', %s, %s)
        """, (
            student_id,
            rp_points,
            tournament_id,
            f"Tournament reward: {reward['champion_title']}"
        ))

        # 6. Create Phase Coin wallet if it does not exist.
        cursor.execute("""
            INSERT INTO phase_coin_wallets (user_id, balance)
            VALUES (%s, 0)
            ON DUPLICATE KEY UPDATE user_id = user_id
        """, (student_id,))

        # 7. Credit Phase Coins.
        cursor.execute("""
            UPDATE phase_coin_wallets
            SET balance = balance + %s
            WHERE user_id = %s
        """, (phase_coins, student_id))

        # 8. Record Phase Coin transaction.
        cursor.execute("""
            INSERT INTO phase_coin_transactions
                (user_id, transaction_type, amount, description,
                 reference_type, reference_id, admin_id)
            VALUES (%s, 'credit', %s, %s, %s, %s, NULL)
        """, (
            student_id,
            phase_coins,
            f"Tournament reward: {reward['champion_title']}",
            'tournament_reward',
            winner_id
        ))

        # 9. Mark the reward as claimed.
        cursor.execute("""
            UPDATE tournament_reward_winners
            SET claimed_at = NOW()
            WHERE winner_id = %s
              AND claimed_at IS NULL
        """, (winner_id,))

        if cursor.rowcount != 1:
            raise Exception("Reward was already claimed.")

        # 10. Commit all operations together.
        conn.commit()

        flash(
            f"Congratulations! You received {rp_points} RP "
            f"and {phase_coins} Phase Coins!",
            "success"
        )

    except Exception as e:
        conn.rollback()

        print("Tournament Reward Claim Error:", e)

        flash(str(e), "error")

    finally:
        cursor.close()
        conn.close()

    return redirect(url_for('rewards'))

@app.route('/student/assignments', methods=['GET', 'POST'])
def student_assignments():
    if 'user_id' not in session or session.get('role') != 'student':
        return redirect(url_for('login'))

    student_id = session['user_id']

    conn = get_db_connection()
    if conn is None:
        flash("Database Connection Failed!", "danger")
        return redirect(url_for("login"))

    cursor = conn.cursor()

    try:
        # Handle assignment PDF upload
        if request.method == 'POST' and 'file' in request.files:
            file = request.files['file']
            assignment_id = request.form.get('assignment_id')

            if not assignment_id:
                flash("Invalid assignment.", "danger")
                return redirect(url_for('student_assignments'))

            if not file or file.filename == '':
                flash("Please select a PDF file.", "warning")
                return redirect(url_for('student_assignments'))

            if not file.filename.lower().endswith('.pdf'):
                flash("Only PDF files are allowed.", "danger")
                return redirect(url_for('student_assignments'))

            # Verify the assignment exists and its deadline has not passed
            cursor.execute("""
                SELECT id, deadline
                FROM assignments
                WHERE id = %s
            """, (assignment_id,))

            assignment = cursor.fetchone()

            if not assignment:
                flash("Assignment not found.", "warning")
                return redirect(url_for('student_assignments'))

            deadline = assignment['deadline']

            if deadline and deadline < datetime.now():
                flash("The submission deadline has passed.", "danger")
                return redirect(url_for('student_assignments'))

            # Prevent a second submission if one already exists
            cursor.execute("""
                SELECT submission_id
                FROM assignment_submissions
                WHERE assignment_id = %s AND student_id = %s
                LIMIT 1
            """, (assignment_id, student_id))

            existing_submission = cursor.fetchone()

            if existing_submission:
                flash("You have already submitted this assignment.", "warning")
                return redirect(url_for('student_assignments'))

            filename = (
                f"Student_{student_id}_Assign_{assignment_id}_"
                f"{int(datetime.now().timestamp())}.pdf"
            )

            os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)

            file_path = os.path.join(
                app.config['UPLOAD_FOLDER'],
                filename
            )

            file.save(file_path)

            try:
                cursor.execute("""
                    INSERT INTO assignment_submissions
                        (assignment_id, student_id, submission_link)
                    VALUES (%s, %s, %s)
                """, (
                    assignment_id,
                    student_id,
                    f"uploads/{filename}"
                ))

                conn.commit()
                flash("Assignment submitted successfully!", "success")

            except Exception:
                conn.rollback()

                # Remove the saved file if the database insert failed
                if os.path.exists(file_path):
                    os.remove(file_path)
                app.logger.exception("Failed to save assignment submission")
                flash("Could not save your submission.", "danger")
            return redirect(url_for('student_assignments'))
        # Fetch every assignment and only this student's latest submission
        cursor.execute("""
    SELECT
        a.*,
        s.submission_id,
        s.submission_link,
        s.marks_awarded,
        s.submitted_at
    FROM assignments AS a
    LEFT JOIN (
        SELECT
            assignment_id,
            student_id,
            MAX(submission_id) AS latest_submission_id
        FROM assignment_submissions
        WHERE student_id = %s
        GROUP BY assignment_id, student_id
    ) AS latest
        ON latest.assignment_id = a.id
    LEFT JOIN assignment_submissions AS s
        ON s.submission_id = latest.latest_submission_id
    ORDER BY a.deadline ASC
""", (student_id,))

        assignments = cursor.fetchall()

    except Exception:
        conn.rollback()
        app.logger.exception("Error loading student assignments")
        flash("Could not load assignments. Please try again.", "danger")
        assignments = []

    finally:
        cursor.close()
        conn.close()

    return render_template(
        "student_assignments.html",
        assignments=assignments,
        now=datetime.now()
    )
@app.route("/chatbot", methods=["GET", "POST"])
def chatbot():

    if request.method == "GET":
        return render_template("chatbot.html")

    try:
        # Get question from chatbot.html
        data = request.get_json()

        if not data:
            return jsonify({
                "error": "No data received."
            }), 400

        message = data.get("message", "").strip()

        if not message:
            return jsonify({
                "error": "Please enter a question."
            }), 400

        # Get API key from Render Environment Variables
        api_key = os.getenv("OPENROUTER_API_KEY", "").strip()

        if not api_key:
            print("OPENROUTER_API_KEY is missing!")

            return jsonify({
                "error": "AI service is not configured."
            }), 500

        # Send request to OpenRouter
        response = requests.post(
            "https://openrouter.ai/api/v1/chat/completions",

            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",

                # Optional but recommended
                "HTTP-Referer": "https://studentportal-rk08.onrender.com",
                "X-Title": "Student Portal AI Assistant"
            },

            json={
                "model": "openrouter/free",

                "messages": [
                    {
                        "role": "system",
                        "content": (
                            "You are an AI Study Assistant "
                            "for a university student portal. "

                            "Answer study-related questions clearly "
                            "and accurately. "

                            "Explain difficult concepts in simple "
                            "language and use examples when helpful. "

                            "You can help with programming, "
                            "Data Structures, Algorithms, "
                            "Machine Learning, Deep Learning, "
                            "NLP, LLMs, SQL, DBMS, mathematics "
                            "and other academic topics."
                        )
                    },
                    {
                        "role": "user",
                        "content": message
                    }
                ],

                "temperature": 0.7,

                "max_tokens": 1000,

                "stream": False
            },

            timeout=120
        )

        # Print error in Render logs if OpenRouter fails
        print(
            "OpenRouter Status:",
            response.status_code
        )

        if response.status_code != 200:

            print(
                "OpenRouter Error:",
                response.text
            )

            return jsonify({
                "error": "AI service returned an error."
            }), 500

        # Convert response to JSON
        result = response.json()

        # Extract AI answer
        answer = (
            result
            .get("choices", [{}])[0]
            .get("message", {})
            .get("content")
        )

        if not answer:

            return jsonify({
                "error": "AI did not return a response."
            }), 500

        # Send answer back to chatbot.html
        return jsonify({
            "response": answer
        })

    except requests.exceptions.Timeout:

        return jsonify({
            "error": "AI response timed out. Please try again."
        }), 504

    except requests.exceptions.RequestException as e:

        print(
            "OpenRouter connection error:",
            repr(e)
        )

        return jsonify({
            "error": "Unable to connect to AI service."
        }), 503

    except Exception as e:

        print(
            "Chatbot error:",
            repr(e)
        )

        return jsonify({
            "error": "Something went wrong."
        }), 500

from flask import render_template, session, redirect, url_for, flash
from decimal import Decimal


# =========================================================
# xS + RAZORPAY TEST PAYMENT INTEGRATION
# Uses existing PyMySQL get_db_connection()
# =========================================================

def payment_json_error(message, status_code=400):
    return jsonify({"success": False, "error": message}), status_code


from flask import request, redirect, url_for, session, flash
from decimal import Decimal

from decimal import Decimal
from flask import render_template, redirect, url_for, session, flash


@app.route('/fine')
def fine():
    # Allow only logged-in students
    if 'user_id' not in session or session.get('role') != 'student':
        return redirect(url_for('login'))

    user_id = session['user_id']
    conn = get_db_connection()

    if conn is None:
        flash("Database connection failed.", "danger")
        return redirect(url_for('home'))

    cursor = conn.cursor()

    try:
        # Fetch all fines belonging to this student
        cursor.execute("""
            SELECT id, fine_type, description, amount,
                   imposed_date, status
            FROM fines
            WHERE user_id = %s
            ORDER BY imposed_date DESC, id DESC
        """, (user_id,))

        fines = cursor.fetchall()

        # Calculate outstanding dues from pending fines only
        total_due = sum(
            (
                Decimal(str(item['amount']))
                for item in fines
                if str(item['status']).strip().lower() == 'pending'
            ),
            Decimal('0.00')
        )

        pending_count = sum(
            1 for item in fines
            if str(item['status']).strip().lower() == 'pending'
        )

        # Fetch Phase Coins balance
        cursor.execute("""
            SELECT balance
            FROM phase_coin_wallets
            WHERE user_id = %s
        """, (user_id,))

        wallet = cursor.fetchone()
        wallet_balance = wallet['balance'] if wallet else 0

        return render_template(
            'fine.html',
            fines=fines,
            total_due=total_due,
            pending_count=pending_count,
            wallet_balance=wallet_balance
        )

    except Exception:
        app.logger.exception("Unable to load student fines")
        flash("Unable to load your fines. Please try again.", "danger")
        return redirect(url_for('home'))

    finally:
        cursor.close()
        conn.close()

@app.route('/fine/<int:fine_id>/pay-with-coins', methods=['POST'])
def pay_fine_with_coins(fine_id):
    if (
        'user_id' not in session
        or session.get('role') != 'student'
    ):
        return redirect(url_for('login'))

    user_id = session['user_id']

    conn = get_db_connection()

    if conn is None:
        flash("Database connection failed.", "danger")
        return redirect(url_for('fine'))

    cursor = conn.cursor()

    try:
        # Start transaction
        conn.begin()

        # 1. Find and lock the requested fine
        cursor.execute("""
            SELECT id, user_id, amount, status
            FROM fines
            WHERE id = %s
            FOR UPDATE
        """, (fine_id,))

        fine_record = cursor.fetchone()

        if not fine_record:
            conn.rollback()
            flash("Fine ID does not exist in the database.", "danger")
            return redirect(url_for('fine'))

        # 2. Verify the fine belongs to the logged-in student
        if int(fine_record['user_id']) != int(user_id):
            conn.rollback()
            flash(
                "This fine does not belong to your account.",
                "danger"
            )
            return redirect(url_for('fine'))

        # 3. Ensure the fine is pending
        if str(fine_record['status']).strip().lower() != 'pending':
            conn.rollback()
            flash("This fine is not pending payment.", "warning")
            return redirect(url_for('fine'))

        # 4. Calculate required Phase Coins
        amount = Decimal(str(fine_record['amount']))

        if (
            not amount.is_finite()
            or amount <= 0
            or amount != amount.to_integral_value()
        ):
            conn.rollback()
            flash(
                "The fine must have a positive whole-rupee amount.",
                "danger"
            )
            return redirect(url_for('fine'))

        coins_required = int(amount)

        # 5. Lock the student's wallet
        cursor.execute("""
            SELECT balance
            FROM phase_coin_wallets
            WHERE user_id = %s
            FOR UPDATE
        """, (user_id,))

        wallet = cursor.fetchone()

        if not wallet:
            conn.rollback()
            flash(
                "Your Phase Coins wallet was not found.",
                "danger"
            )
            return redirect(url_for('fine'))

        if int(wallet['balance']) < coins_required:
            conn.rollback()
            flash(
                f"Insufficient Phase Coins. You need {coins_required} coins.",
                "warning"
            )
            return redirect(url_for('fine'))

        # 6. Deduct coins safely
        cursor.execute("""
            UPDATE phase_coin_wallets
            SET balance = balance - %s
            WHERE user_id = %s
              AND balance >= %s
        """, (coins_required, user_id, coins_required))

        if cursor.rowcount != 1:
            conn.rollback()
            flash(
                "Unable to deduct coins. Please try again.",
                "danger"
            )
            return redirect(url_for('fine'))

        # 7. Record the debit in transaction history
        cursor.execute("""
            INSERT INTO phase_coin_transactions
                (
                    user_id,
                    transaction_type,
                    amount,
                    description,
                    reference_type,
                    reference_id
                )
            VALUES (%s, 'debit', %s, %s, 'fine', %s)
        """, (
            user_id,
            coins_required,
            f"Payment for fine #{fine_id}",
            fine_id
        ))

        # 8. Update status using the exact ENUM value
        cursor.execute("""
            UPDATE fines
            SET status = 'Paid'
            WHERE id = %s
              AND user_id = %s
              AND status = 'Pending'
        """, (fine_id, user_id))

        if cursor.rowcount != 1:
            conn.rollback()
            flash(
                "Fine status changed. Please refresh and try again.",
                "warning"
            )
            return redirect(url_for('fine'))

        # 9. Commit all changes together
        conn.commit()

        flash(
            f"Fine paid successfully using {coins_required} Phase Coins!",
            "success"
        )

    except Exception:
        conn.rollback()
        app.logger.exception("Phase Coins fine payment failed")
        flash(
            "Payment failed. Please check your wallet and fine status.",
            "danger"
        )

    finally:
        cursor.close()
        conn.close()

    return redirect(url_for('fine'))

@app.route('/admin/phase-coins/credit', methods=['POST'])
def admin_credit_phase_coins():
    if (
        'user_id' not in session
        or session.get('role') != 'admin'
    ):
        flash("Admin access required.", "danger")
        return redirect(url_for('login'))

    student_id = request.form.get('user_id', type=int)
    amount_text = request.form.get('amount_rupees', '').strip()
    payment_reference = (
        request.form.get('payment_reference', '').strip() or None
    )
    notes = request.form.get('notes', '').strip() or None

    if not student_id or not amount_text:
        flash("Select a student and enter the amount.", "danger")
        return redirect(url_for('admin_phase_coins'))

    try:
        amount_rupees = Decimal(amount_text)

        if (
            not amount_rupees.is_finite()
            or amount_rupees <= 0
            or amount_rupees != amount_rupees.to_integral_value()
        ):
            raise ValueError("Enter a positive whole-rupee amount.")

        coins = int(amount_rupees)

        if coins > 2_000_000_000:
            raise ValueError("Amount exceeds the permitted limit.")

    except Exception:
        flash("Enter a valid positive whole-rupee amount.", "danger")
        return redirect(url_for('admin_phase_coins'))

    conn = get_db_connection()

    if conn is None:
        flash("Database connection failed.", "danger")
        return redirect(url_for('admin_phase_coins'))

    cursor = conn.cursor()

    try:
        conn.begin()

        # Confirm the selected account is a student.
        cursor.execute("""
            SELECT id
            FROM users
            WHERE id = %s AND LOWER(role) = 'student'
            FOR UPDATE
        """, (student_id,))

        if not cursor.fetchone():
            conn.rollback()
            flash("Student account not found.", "danger")
            return redirect(url_for('admin_phase_coins'))

        # Create a wallet if this student has none.
        cursor.execute("""
            INSERT INTO phase_coin_wallets (user_id, balance)
            VALUES (%s, 0)
            ON DUPLICATE KEY UPDATE user_id = VALUES(user_id)
        """, (student_id,))

        cursor.execute("""
            SELECT balance
            FROM phase_coin_wallets
            WHERE user_id = %s
            FOR UPDATE
        """, (student_id,))

        wallet = cursor.fetchone()

        if wallet['balance'] + coins > 2_000_000_000:
            conn.rollback()
            flash("Wallet balance would exceed the permitted limit.", "danger")
            return redirect(url_for('admin_phase_coins'))

        cursor.execute("""
            UPDATE phase_coin_wallets
            SET balance = balance + %s
            WHERE user_id = %s
        """, (coins, student_id))

        # Record the real-money receipt.
        cursor.execute("""
            INSERT INTO phase_coin_topups
                (user_id, amount_rupees, coins_credited,
                 payment_reference, received_by, notes)
            VALUES (%s, %s, %s, %s, %s, %s)
        """, (
            student_id,
            amount_rupees,
            coins,
            payment_reference,
            session['user_id'],
            notes
        ))

        topup_id = cursor.lastrowid

        # Keep an auditable wallet ledger entry.
        cursor.execute("""
            INSERT INTO phase_coin_transactions
                (user_id, transaction_type, amount, description,
                 reference_type, reference_id, admin_id)
            VALUES (%s, 'credit', %s, %s, 'topup', %s, %s)
        """, (
            student_id,
            coins,
            f"Admin credit: {coins} Phase Coins",
            topup_id,
            session['user_id']
        ))

        conn.commit()
        flash(
            f"{coins} Phase Coins credited successfully.",
            "success"
        )

    except Exception:
        conn.rollback()
        app.logger.exception("Phase Coins credit failed")
        flash("Could not credit coins. Check the server logs.", "danger")

    finally:
        cursor.close()
        conn.close()

    return redirect(url_for('admin_phase_coins'))
@app.route('/admin/phase-coins')
def admin_phase_coins():
    if (
        'user_id' not in session
        or session.get('role') != 'admin'
    ):
        return redirect(url_for('login'))

    conn = get_db_connection()

    if conn is None:
        flash("Database connection failed.", "danger")
        return redirect(url_for('home'))

    cursor = conn.cursor()

    try:
        cursor.execute("""
            SELECT id, name
            FROM users
            WHERE LOWER(role) = 'student'
            ORDER BY name
        """)
        students = cursor.fetchall()

        return render_template(
            'admin_phase_coins.html',
            students=students
        )
    finally:
        cursor.close()
        conn.close()

@app.route('/repeater')
def repeater_status():
    # Security check: User logged in hai ya nahi
    if 'user_id' not in session or session['role'] != 'student':
        return redirect(url_for('login'))

    student_id = session['user_id']
    conn = get_db_connection()
    if conn is None:
        flash("Database Connection Failed!", "danger")
        return redirect(url_for("login"))
    
    cursor = conn.cursor()

    # Repeater table se student ka data fetch karna
    cursor.execute("SELECT course_code, failed_id FROM repeater WHERE student_id = %s", (student_id,))
    failed_subjects = cursor.fetchall()
    
    cursor.close()
    conn.close()

    # Data ko repeater.html par bhej do
    return render_template('repeater.html', failed_subjects=failed_subjects)
@app.route('/results')
def result_list():
    if 'user_id' not in session or session['role'] != 'student':
        return redirect(url_for('login'))

    student_id = session['user_id']
    conn = get_db_connection()
    cursor = conn.cursor()

    # Fetch all marksheets for this student
    cursor.execute("SELECT * FROM marksheet_list WHERE student_id = %s", (student_id,))
    marksheets = cursor.fetchall()

    cursor.close()
    conn.close()

    return render_template('result_list.html', marksheets=marksheets)


@app.route('/view_marksheet/<int:marksheet_id>')
def view_marksheet(marksheet_id):
    # Check if user is logged in
    if 'user_id' not in session or session['role'] != 'student':
        return redirect(url_for('login'))

    student_id = session['user_id']
    conn = get_db_connection()
    cursor = conn.cursor() # Ensure 'dictionary=True' nahi hataya hai (Sirf in dono naye routes par 'dictionary=True' chahiye hota hai kyunki hum marksheet['item'] aise likh rahe hain)

    # 1. Fetch marksheet WITH SECURITY CHECK (Sirf wahi marksheet laao jiska id aur student_id dono match hon)
    cursor.execute("SELECT * FROM marksheet_list WHERE id = %s AND student_id = %s", (marksheet_id, student_id))
    marksheet = cursor.fetchone()

    # Agar marksheet nahi mili, iska matlab student kisi aur ka result URL change karke dekhne ki koshish kar raha hai
    if not marksheet:
        cursor.close()
        conn.close()
        return "Unauthorized Access! Yeh result aapka nahi hai.", 403

    # 2. Fetch all subjects for this marksheet
    cursor.execute("SELECT * FROM marksheet_details WHERE marksheet_id = %s", (marksheet_id,))
    subjects = cursor.fetchall()
    
    # 3. Fetch User Details strictly using current session ID
    cursor.execute("SELECT * FROM users WHERE id = %s", (student_id,))
    user_info = cursor.fetchone()

    cursor.close()
    conn.close()

    return render_template('detailed_marksheet.html', marksheet=marksheet, subjects=subjects, user_info=user_info)
import os
from werkzeug.utils import secure_filename

# 1. View & Edit Profile Route
@app.route('/profile', methods=['GET', 'POST'])
def profile():
    if 'user_id' not in session or session['role'] != 'student':
        return redirect(url_for('login'))
    
    student_id = session['user_id']
    conn = get_db_connection()
    cursor = conn.cursor()

    if request.method == 'POST':
        phone = request.form.get('phone')
        dob = request.form.get('dob')
        gender = request.form.get('gender')
        course = request.form.get('course')
        branch = request.form.get('branch')
        semester = request.form.get('semester')
        university = request.form.get('university')
        bio = request.form.get('bio')
        skills = request.form.get('skills')
        github = request.form.get('github')
        linkedin = request.form.get('linkedin')

        # Handle Profile Photo Upload
        photo_filename = None
        if 'profile_photo' in request.files:
            file = request.files['profile_photo']
            if file and file.filename != '':
                photo_filename = secure_filename(file.filename)
                upload_folder = os.path.join('static', 'uploads')
                os.makedirs(upload_folder, exist_ok=True)
                file.save(os.path.join(upload_folder, photo_filename))

        # Check if profile exists, update or insert
        cursor.execute("SELECT id FROM student_profiles WHERE student_id = %s", (student_id,))
        existing = cursor.fetchone()

        if existing:
            if photo_filename:
                cursor.execute("""
                    UPDATE student_profiles SET phone=%s, date_of_birth=%s, gender=%s, course=%s, 
                    branch=%s, semester=%s, university=%s, profile_photo=%s, bio=%s, skills=%s, github=%s, linkedin=%s 
                    WHERE student_id=%s
                """, (phone, dob, gender, course, branch, semester, university, photo_filename, bio, skills, github, linkedin, student_id))
            else:
                cursor.execute("""
                    UPDATE student_profiles SET phone=%s, date_of_birth=%s, gender=%s, course=%s, 
                    branch=%s, semester=%s, university=%s, bio=%s, skills=%s, github=%s, linkedin=%s 
                    WHERE student_id=%s
                """, (phone, dob, gender, course, branch, semester, university, bio, skills, github, linkedin, student_id))
        else:
            cursor.execute("""
                INSERT INTO student_profiles (student_id, phone, date_of_birth, gender, course, branch, semester, university, profile_photo, bio, skills, github, linkedin, rp_points)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 0)
            """, (student_id, phone, dob, gender, course, branch, semester, university, photo_filename, bio, skills, github, linkedin))
        
        conn.commit()
        cursor.close()
        conn.close()
        flash("Profile updated successfully!", "success")
        return redirect(url_for('profile'))

    # Fetch Profile & User Details + RP History
    cursor.execute("SELECT * FROM users WHERE id = %s", (student_id,))
    user = cursor.fetchone()

    cursor.execute("SELECT * FROM student_profiles WHERE student_id = %s", (student_id,))
    profile_data = cursor.fetchone()

    cursor.execute("SELECT * FROM rp_transactions WHERE student_id = %s ORDER BY created_at DESC", (student_id,))
    rp_history = cursor.fetchall()
    # -------------------------------------------------
# TOURNAMENT STATISTICS
# -------------------------------------------------

# Total tournaments enrolled
    cursor.execute("""
        SELECT COUNT(*) AS total_enrolled
        FROM tournament_registrations
        WHERE student_id = %s
        AND registration_status = 'Registered'
    """, (student_id,))

    tournament_stats = cursor.fetchone()

    total_tournaments = tournament_stats['total_enrolled'] or 0


    # Total tournaments won
    cursor.execute("""
        SELECT COUNT(*) AS total_won
        FROM tournament_registrations
        WHERE student_id = %s
        AND registration_status = 'Registered'
        AND result = 'Winner'
    """, (student_id,))

    win_data = cursor.fetchone()

    tournaments_won = win_data['total_won'] or 0


    # Win percentage
    if total_tournaments > 0:
        tournament_win_rate = round(
            (tournaments_won / total_tournaments) * 100,
            1
        )
    else:
        tournament_win_rate = 0


    # Recent tournament history
    cursor.execute("""
        SELECT
            t.tournament_id,
            t.title,
            t.tournament_date,
            t.venue,
            tr.attendance_percentage,
            tr.result,
            tr.registered_at

        FROM tournament_registrations tr

        INNER JOIN tournaments t
            ON tr.tournament_id = t.tournament_id

        WHERE tr.student_id = %s
        AND tr.registration_status = 'Registered'

        ORDER BY tr.registered_at DESC
    """, (student_id,))

    tournament_history = cursor.fetchall()
    # -------------------------------------------------
# TOURNAMENT CHAMPION ACHIEVEMENTS
# -------------------------------------------------

    cursor.execute("""
        SELECT
            t.tournament_id,
            t.title AS tournament_title,
            rw.champion_title,
            tr.claimed_at
        FROM tournament_reward_winners tr
        INNER JOIN tournaments t
            ON tr.tournament_id = t.tournament_id
        INNER JOIN tournament_rewards rw
            ON tr.tournament_id = rw.tournament_id
        WHERE tr.student_id = %s
        AND tr.is_winner = 1
        AND tr.claimed_at IS NOT NULL
        ORDER BY tr.claimed_at DESC
    """, (student_id,))

    champion_achievements = cursor.fetchall()

    total_champion_titles = len(champion_achievements)

    cursor.close()
    conn.close()

    return render_template(
    'profile.html',
    user=user,
    profile=profile_data,
    rp_history=rp_history,

    total_tournaments=total_tournaments,
    tournaments_won=tournaments_won,
    tournament_win_rate=tournament_win_rate,
    tournament_history=tournament_history,
    champion_achievements=champion_achievements,
    total_champion_titles=total_champion_titles
)


# 2. Game Center Dashboard
@app.route('/games')
def game_center():
    if 'user_id' not in session or session['role'] != 'student':
        return redirect(url_for('login'))
    student_id = session['user_id']

    dues_status = student_has_pending_dues(student_id)

    if dues_status is None:
        flash("Unable to verify your dues. Please try again.", "danger")
        return redirect(url_for('home'))

    if dues_status:
        flash("Clear your dues first!", "warning")
        return redirect(url_for('fine'))
    
    student_id = session['user_id']
    conn = get_db_connection()
    cursor = conn.cursor()

    # Active games fetch karo
    cursor.execute("SELECT * FROM games WHERE status = 'active'")
    games = cursor.fetchall()

    # Get student RP
    cursor.execute("SELECT rp_points FROM student_profiles WHERE student_id = %s", (student_id,))
    p_data = cursor.fetchone()
    student_rp = p_data['rp_points'] if p_data else 0

    # Find out which games this student has already completed
    cursor.execute("SELECT game_id FROM game_attempts WHERE student_id = %s AND status = 'completed'", (student_id,))
    completed_games = {row['game_id'] for row in cursor.fetchall()}

    cursor.close()
    conn.close()

    return render_template('game_center.html', games=games, student_rp=student_rp, completed_games=completed_games)


# 3. Play Game Route
@app.route('/game/<int:game_id>')
def play_game(game_id):
    if 'user_id' not in session or session['role'] != 'student':
        return redirect(url_for('login'))
    dues_status = student_has_pending_dues(session['user_id'])

    if dues_status is None:
        flash("Unable to verify your dues. Please try again.", "danger")
        return redirect(url_for('home'))

    if dues_status:
        flash("Clear your dues first!", "warning")
        return redirect(url_for('fine'))
    
    student_id = session['user_id']
    conn = get_db_connection()
    cursor = conn.cursor()

    cursor.execute("SELECT * FROM games WHERE id = %s AND status = 'active'", (game_id,))
    game = cursor.fetchone()
    if not game:
        flash("Game not available or inactive.", "danger")
        return redirect(url_for('game_center'))

    # Check if already completed and replay is not allowed
    if not game['allow_replay']:
        cursor.execute("SELECT * FROM game_attempts WHERE student_id = %s AND game_id = %s AND status = 'completed'", (student_id, game_id))
        if cursor.fetchone():
            flash("You have already completed this game!", "warning")
            return redirect(url_for('game_center'))

    cursor.execute("SELECT id, question_text, option_a, option_b, option_c, option_d, question_order FROM game_questions WHERE game_id = %s ORDER BY question_order ASC", (game_id,))
    questions = cursor.fetchall()

    cursor.close()
    conn.close()

    return render_template('play_game.html', game=game, questions=questions)


@app.route('/game/<int:game_id>/submit', methods=['POST'])
def submit_game(game_id):
    if 'user_id' not in session or session['role'] != 'student':
        return redirect(url_for('login'))
    
    student_id = session['user_id']
    conn = get_db_connection()
    cursor = conn.cursor()

    cursor.execute("SELECT * FROM games WHERE id = %s", (game_id,))
    game = cursor.fetchone()
    if not game:
        return redirect(url_for('game_center'))

    # Fetch questions and correct options from DB (Secure Server-side check)
    cursor.execute("SELECT id, correct_option, rp_points FROM game_questions WHERE game_id = %s", (game_id,))
    questions = {q['id']: q for q in cursor.fetchall()}

    correct_answers = 0
    total_questions = len(questions)
    rp_earned = 0

    for q_id, q_data in questions.items():
        user_answer = request.form.get(f'question_{q_id}')
        if user_answer and user_answer.upper() == q_data['correct_option']:
            correct_answers += 1
            rp_earned += q_data['rp_points']

    try:
        # 1. Ensure student profile entry exists so RP doesn't fail
        cursor.execute("SELECT id FROM student_profiles WHERE student_id = %s", (student_id,))
        if not cursor.fetchone():
            cursor.execute("INSERT INTO student_profiles (student_id, rp_points) VALUES (%s, 0)", (student_id,))

        # 2. Record game attempt
        cursor.execute("""
            INSERT INTO game_attempts (student_id, game_id, total_questions, correct_answers, rp_earned, status, completed_at)
            VALUES (%s, %s, %s, %s, %s, 'completed', NOW())
        """, (student_id, game_id, total_questions, correct_answers, rp_earned))
        
        attempt_id = cursor.lastrowid

        # 3. Update student RP points
        cursor.execute("UPDATE student_profiles SET rp_points = rp_points + %s WHERE student_id = %s", (rp_earned, student_id))

        # 4. Log transaction history
        if rp_earned > 0:
            cursor.execute("""
                INSERT INTO rp_transactions (student_id, points, transaction_type, reference_id, description)
                VALUES (%s, %s, 'game', %s, %s)
            """, (student_id, rp_earned, attempt_id, f"Completed game: {game['name']}"))

        conn.commit()
    except Exception as e:
        conn.rollback()
        print(f"Error updating RP: {e}")
    finally:
        cursor.close()
        conn.close()

    return render_template('game_result.html', game=game, correct_answers=correct_answers, total_questions=total_questions, rp_earned=rp_earned)
# 1. View RP Shop
@app.route('/shop')
def rp_shop():
    if 'user_id' not in session or session['role'] != 'student':
        return redirect(url_for('login'))
    
    student_id = session['user_id']
    conn = get_db_connection()
    cursor = conn.cursor()

    # Get student RP from student_profiles
    cursor.execute("SELECT rp_points FROM student_profiles WHERE student_id = %s", (student_id,))
    p_data = cursor.fetchone()
    student_rp = p_data['rp_points'] if p_data else 0

    # Create dummy user object for template compatibility
    student_obj = {'rp_points': student_rp}

    # Fetch active shop items
    cursor.execute("SELECT * FROM shop WHERE status = 'active'")
    shop_items = cursor.fetchall()

    cursor.close()
    conn.close()

    return render_template('shop.html', student=student_obj, shop_items=shop_items)


# 2. Secure Purchase Route (Atomic Update & DB Transaction)
@app.route('/shop/purchase/<int:item_id>', methods=['POST'])
def purchase_shop_item(item_id):
    if 'user_id' not in session or session['role'] != 'student':
        return redirect(url_for('login'))
    
    student_id = session['user_id']
    conn = get_db_connection()
    cursor = conn.cursor()

    try:
        # Fetch item details strictly from DB (Never trust browser data)
        cursor.execute("SELECT * FROM shop WHERE id = %s AND status = 'active'", (item_id,))
        item = cursor.fetchone()
        if not item:
            flash("Invalid or inactive item.", "danger")
            return redirect(url_for('rp_shop'))

        cost = item['rp_cost']

        # Start Transaction & Atomic deduction to prevent race conditions
        cursor.execute("START TRANSACTION")

        # Deduct RP only if student has enough points
        cursor.execute("""
            UPDATE student_profiles 
            SET rp_points = rp_points - %s 
            WHERE student_id = %s AND rp_points >= %s
        """, (cost, student_id, cost))

        if cursor.rowcount == 0:
            cursor.execute("ROLLBACK")
            flash("Not enough RP points to redeem this reward!", "danger")
            return redirect(url_for('rp_shop'))

        # Create Purchase Record
        cursor.execute("""
            INSERT INTO shop_purchases (student_id, shop_item_id, item_name, rp_spent, reward_type, reward_value, status)
            VALUES (%s, %s, %s, %s, %s, %s, 'pending')
        """, (student_id, item['id'], item['item_name'], cost, item['reward_type'], item['reward_value']))
        
        purchase_id = cursor.lastrowid

        # Log RP Transaction (Negative points for spending)
        cursor.execute("""
            INSERT INTO rp_transactions (student_id, points, transaction_type, reference_id, description)
            VALUES (%s, %s, 'deduction', %s, %s)
        """, (student_id, -cost, purchase_id, f"Purchased {item['item_name']} from RP Shop"))

        conn.commit()
        flash(f"Successfully redeemed {item['item_name']}! Request sent to administration.", "success")

    except Exception as e:
        conn.rollback()
        flash("An error occurred during purchase. Please try again.", "danger")
    finally:
        cursor.close()
        conn.close()

    return redirect(url_for('my_purchases'))


# 3. Student Purchases History
@app.route('/shop/my-purchases')
def my_purchases():
    if 'user_id' not in session or session['role'] != 'student':
        return redirect(url_for('login'))
    
    student_id = session['user_id']
    conn = get_db_connection()
    cursor = conn.cursor()

    cursor.execute("SELECT * FROM shop_purchases WHERE student_id = %s ORDER BY purchased_at DESC", (student_id,))
    purchases = cursor.fetchall()

    cursor.close()
    conn.close()

    return render_template('my_purchases.html', purchases=purchases)


# 4. Admin Shop Requests Dashboard
@app.route('/admin/shop/purchases')
def admin_shop_purchases():
    if 'user_id' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))
    
    conn = get_db_connection()
    cursor = conn.cursor()

    cursor.execute("""
        SELECT sp.*, u.name as student_name, u.username as roll_no 
        FROM shop_purchases sp
        JOIN users u ON sp.student_id = u.id
        ORDER BY sp.purchased_at DESC
    """)
    purchases = cursor.fetchall()

    cursor.close()
    conn.close()

    return render_template('admin_shop.html', purchases=purchases)

@app.route(
    '/admin/tournaments',
    methods=['GET', 'POST']
)

@app.route(
    '/admin/tournaments',
    methods=['GET', 'POST']
)
def admin_tournaments():

    if 'user_id' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))

    conn = get_db_connection()

    if conn is None:
        flash("Database Connection Failed!", "danger")
        return redirect(url_for('admin_portal'))

    cursor = conn.cursor()

    try:

        if request.method == 'POST':

            title = request.form.get('title')
            description = request.form.get('description')
            tournament_format = request.form.get('tournament_format')
            venue = request.form.get('venue')
            tournament_date = request.form.get('tournament_date')
            start_time = request.form.get('start_time')
            registration_deadline = request.form.get(
                'registration_deadline'
            )

            min_attendance = request.form.get(
                'min_attendance',
                '80'
            )

            if not title or not description:
                flash("Title and description are required.", "danger")
                return redirect(url_for('admin_tournaments'))

            deadline_datetime = datetime.strptime(
                registration_deadline,
                '%Y-%m-%dT%H:%M'
            )

            cursor.execute("""
                INSERT INTO tournaments
                (
                    title,
                    description,
                    tournament_format,
                    venue,
                    tournament_date,
                    start_time,
                    registration_deadline,
                    min_attendance,
                    status,
                    created_by
                )
                VALUES
                (
                    %s, %s, %s, %s, %s,
                    %s, %s, %s, 'Upcoming', %s
                )
            """, (
                title,
                description,
                tournament_format,
                venue,
                tournament_date,
                start_time,
                deadline_datetime,
                min_attendance,
                session['user_id']
            ))

            conn.commit()

            flash("Tournament created successfully!", "success")
            return redirect(url_for('admin_tournaments'))

        # Fetch tournaments for admin
        cursor.execute("""
            SELECT
                t.*,
                u.name AS admin_name,
                DATE_FORMAT(
                    t.start_time,
                    '%%h:%%i %%p'
                ) AS formatted_start_time
            FROM tournaments t
            LEFT JOIN users u
                ON t.created_by = u.id
            ORDER BY
                t.tournament_date ASC,
                t.start_time ASC
        """)

        tournaments_list = cursor.fetchall()

    except Exception as e:

        conn.rollback()
        app.logger.exception("Admin Tournament Error")

        flash("Unable to process tournament.", "danger")
        tournaments_list = []

    finally:
        cursor.close()
        conn.close()

    return render_template(
        'admin_tournaments.html',
        tournaments=tournaments_list
    )

@app.route(
    '/admin/tournaments/<int:tournament_id>/registered-students',
    methods=['GET']
)
def get_tournament_registered_students(tournament_id):

    if 'user_id' not in session or session.get('role') != 'admin':
        return jsonify({
            'success': False,
            'message': 'Unauthorized'
        }), 403

    conn = get_db_connection()

    if conn is None:
        return jsonify({
            'success': False,
            'message': 'Database connection failed'
        }), 500

    cursor = conn.cursor()

    try:
        cursor.execute("""
            SELECT
                u.id,
                u.name,
                u.username
            FROM tournament_registrations tr
            JOIN users u
                ON u.id = tr.student_id
            WHERE tr.tournament_id = %s
              AND tr.registration_status = 'Registered'
            ORDER BY u.name ASC
        """, (tournament_id,))

        students = cursor.fetchall()

        return jsonify({
            'success': True,
            'students': students
        })

    except Exception:
        app.logger.exception("Registered student fetch error")

        return jsonify({
            'success': False,
            'message': 'Unable to fetch registered students'
        }), 500

    finally:
        cursor.close()
        conn.close()


# 5. Admin Approve Purchase
@app.route('/admin/shop/purchase/<int:purchase_id>/approve', methods=['POST'])
def admin_approve_purchase(purchase_id):
    if 'user_id' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))
    
    conn = get_db_connection()
    cursor = conn.cursor()

    cursor.execute("UPDATE shop_purchases SET status = 'approved' WHERE id = %s", (purchase_id,))
    conn.commit()
    cursor.close()
    conn.close()

    flash("Purchase request approved.", "success")
    return redirect(url_for('admin_shop_purchases'))


# 6. Admin Reject Purchase (with Refund)
@app.route('/admin/shop/purchase/<int:purchase_id>/reject', methods=['POST'])
def admin_reject_purchase(purchase_id):
    if 'user_id' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))
    
    admin_note = request.form.get('admin_note', 'Rejected by admin')
    conn = get_db_connection()
    cursor = conn.cursor()

    try:
        cursor.execute("START TRANSACTION")

        # Get purchase details for refund
        cursor.execute("SELECT * FROM shop_purchases WHERE id = %s AND status = 'pending'", (purchase_id,))
        purchase = cursor.fetchone()

        if purchase:
            # Update status
            cursor.execute("UPDATE shop_purchases SET status = 'rejected', admin_note = %s WHERE id = %s", (admin_note, purchase_id))

            # Refund RP points to student
            cursor.execute("UPDATE student_profiles SET rp_points = rp_points + %s WHERE student_id = %s", (purchase['rp_spent'], purchase['student_id']))

            # Log refund transaction
            cursor.execute("""
                INSERT INTO rp_transactions (student_id, points, transaction_type, reference_id, description)
                VALUES (%s, %s, 'bonus', %s, %s)
            """, (purchase['student_id'], purchase['rp_spent'], purchase_id, f"Refund for rejected: {purchase['item_name']}"))

        conn.commit()
        flash("Purchase request rejected and RP refunded.", "warning")
    except Exception as e:
        conn.rollback()
        flash("Error rejecting purchase.", "danger")
    finally:
        cursor.close()
        conn.close()

    return redirect(url_for('admin_shop_purchases'))
@app.route("/lms")
def lms():
    return render_template("lms.html")
@app.route("/java-course")
def java_course():

    if 'user_id' not in session or session['role'] != 'student':
        return redirect(url_for('login'))

    return render_template("java_course.html", study_materials=get_course_study_materials("CSP0101"))
@app.route("/data_structures-course")
def dsa_course():

    if 'user_id' not in session or session['role'] != 'student':
        return redirect(url_for('login'))

    return render_template("data_structures.html", study_materials=get_course_study_materials("CSP0102"))
@app.route("/adv_dsa")
def adv_dsa_course():

    if 'user_id' not in session or session['role'] != 'student':
        return redirect(url_for('login'))

    return render_template("adv_dsa.html", study_materials=get_course_study_materials("CSL0109"))
@app.route("/Ai")
def Ai_course():

    if 'user_id' not in session or session['role'] != 'student':
        return redirect(url_for('login'))

    return render_template("Ai.html", study_materials=get_course_study_materials("CSL0105"))
@app.route("/lms/placement-readiness")
def placement_course():
    return render_template("placement_course.html", study_materials=get_course_study_materials("CSD0201"))


@app.route("/lms/deep-learning")
def deep_learning_course():
    return render_template("deep_learning_course.html", study_materials=get_course_study_materials("CSE0212[T]"))

@app.route('/genai_course')
def genai_course():
    if 'user_id' not in session:
        return redirect(url_for('login'))

    conn = get_db_connection()
    cursor = conn.cursor()

    cursor.execute("""
        SELECT *
        FROM study_materials
        WHERE course_code = %s
        ORDER BY uploaded_at DESC
    """, ("CSE0213",))

    study_materials = cursor.fetchall()

    cursor.close()
    conn.close()

    return render_template(
        "Genai_course.html",
        study_materials=study_materials
    )

@app.route('/aptitude_course')
def aptitude_course():
    if 'user_id' not in session:
        return redirect(url_for('login'))

    study_materials = get_course_study_materials("AP0201")

    return render_template(
        "Aptitude_reasoning_course.html",
        study_materials=study_materials
    )

@app.route('/python_course')
def python_course():
    if 'user_id' not in session:
        return redirect(url_for('login'))

    study_materials = get_course_study_materials("CSL0203")

    return render_template(
        "python_programming_course.html",
        study_materials=study_materials
    )
@app.route('/announcements')
def announcements():

    if 'user_id' not in session or session.get('role') != 'student':
        return redirect(url_for('login'))

    conn = get_db_connection()

    if conn is None:
        flash("Database Connection Failed!", "danger")
        return redirect(url_for('home'))

    cursor = conn.cursor()

    cursor.execute("""
        SELECT
            id,
            title,
            description,
            category,
            priority,
            published_at,
            expires_at
        FROM announcements
        WHERE is_active = 1
          AND published_at <= NOW()
          AND (
              expires_at IS NULL
              OR expires_at >= NOW()
          )
        ORDER BY published_at DESC
    """)

    all_announcements = cursor.fetchall()

    cursor.close()
    conn.close()

    return render_template(
        "announcement.html",
        announcements=all_announcements
    )


@app.route("/internal_marks")
def internal_marks():

    # Only students can access internal marks
    if 'user_id' not in session or session['role'] != 'student':
        return redirect(url_for('login'))

    student_id = session['user_id']

    # -----------------------------------------
    # Get selected phase
    # -----------------------------------------
    selected_phase = request.args.get("phase", "phase1")

    # Only allow valid phases
    allowed_phases = {
        "phase1": "phase1_marks",
        "phase2": "phase2_marks"
    }

    # If invalid phase is supplied, default to Phase-1
    if selected_phase not in allowed_phases:
        selected_phase = "phase1"

    table_name = allowed_phases[selected_phase]

    # -----------------------------------------
    # Get selected evaluation component
    # -----------------------------------------
    selected_type = request.args.get("type")

    marks = []

    # -----------------------------------------
    # Allowed database columns
    # -----------------------------------------
    allowed_columns = {
        "class_participation": "class_participation",
        "progressive_eval": "progressive_eval",
        "internal_viva": "internal_viva",
        "mid_term_1": "mid_term_1",
        "mid_term_2": "mid_term_2"
    }

    # -----------------------------------------
    # Fetch marks
    # -----------------------------------------
    if selected_type and selected_type in allowed_columns:

        column = allowed_columns[selected_type]

        conn = get_db_connection()

        if conn is None:
            flash("Database Connection Failed!", "danger")
            return redirect(url_for("home"))

        cursor = conn.cursor()

        # Only show courses where the selected
        # evaluation component has marks uploaded.
        query = f"""
            SELECT
                course_code,
                {column} AS marks
            FROM {table_name}
            WHERE student_id = %s
              AND {column} IS NOT NULL
            ORDER BY course_code
        """

        cursor.execute(query, (student_id,))

        marks = cursor.fetchall()

        cursor.close()
        conn.close()

    # -----------------------------------------
    # Send data to template
    # -----------------------------------------
    return render_template(
        "internal_marks.html",
        marks=marks,
        selected_type=selected_type,
        selected_phase=selected_phase
    )


@app.route('/phase2')
def phase2():
    return render_template('phase2.html')

@app.route('/uploads/<filename>')
def serve_file(filename):
    return send_from_directory(app.config['UPLOAD_FOLDER'], filename)

# --- ADMIN MODULE ---

# --- ADMIN MODULE ---

from datetime import datetime
from flask import render_template, request, redirect, url_for, session, flash





@app.route('/admin', methods=['GET'])
def admin_portal():

    if 'user_id' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))

    conn = get_db_connection()

    if conn is None:
        flash("Database Connection Failed!", "danger")
        return redirect(url_for("login"))

    cursor = conn.cursor()

    students = []
    assignments = []
    submissions = []
    admin_quizzes = []
    study_material_records = []
    phase2_students = []
    assignment_courses = []

    phase2_courses = [
        "CSD0201",
        "CSE0212[T]",
        "CSE0212[P]",
        "CSE0213[T]",
        "CSE0213[P]",
        "CSL0203[T]",
        "CSL0203[P]",
        "AP0201"
    ]

    selected_assign_id = request.args.get('assign_id')
    selected_phase2_course = request.args.get(
        'phase2_course_code', ''
    )
    selected_phase2_date = request.args.get(
        'phase2_date', datetime.now().strftime('%Y-%m-%d')
    )

    current_date = datetime.now().strftime('%Y-%m-%d')

    try:
        # PHASE-2 ATTENDANCE
        if request.args.get('attendance_tab') == 'phase2_attendance':

            if selected_phase2_course not in phase2_courses:
                flash("Please select a valid Phase-2 course.", "warning")

            else:
                try:
                    date.fromisoformat(selected_phase2_date)
                except (ValueError, TypeError):
                    selected_phase2_date = current_date

                cursor.execute("""
                    SELECT
                        u.id,
                        u.name,
                        COALESCE(pa.status, 'A') AS status
                    FROM users AS u
                    LEFT JOIN phase2_attendance AS pa
                        ON pa.student_id = u.id
                        AND pa.course_code = %s
                        AND pa.attendance_date = %s
                    WHERE u.role = 'student'
                    ORDER BY u.name
                """, (
                    selected_phase2_course,
                    selected_phase2_date
                ))

                phase2_students = cursor.fetchall()

        # PHASE-1 STUDENTS
        try:
            cursor.execute("""
                SELECT id, name
                FROM users
                WHERE role = 'student'
                ORDER BY name
            """)
            students = cursor.fetchall()

        except Exception:
            app.logger.exception("Failed to load Phase-1 students")

        # ASSIGNMENT COURSES: PHASE-1 + PHASE-2
        # Start with all configured Phase-2 courses so they
        # appear even before attendance is recorded.
        assignment_courses = list(phase2_courses)

        try:
            cursor.execute("""
                SELECT course_code
                FROM attendance_phase1
                WHERE course_code IS NOT NULL
                  AND course_code != ''

                UNION

                SELECT course_code
                FROM phase2_attendance
                WHERE course_code IS NOT NULL
                  AND course_code != ''

                ORDER BY course_code
            """)

            attendance_courses = [
                row['course_code']
                for row in cursor.fetchall()
            ]

            # Merge and remove duplicates
            assignment_courses = sorted(
                set(assignment_courses + attendance_courses)
            )

        except Exception:
            app.logger.exception(
                "Failed to load attendance course codes"
            )

        # EXISTING ASSIGNMENTS
        try:
            cursor.execute("""
                SELECT *
                FROM assignments
                ORDER BY created_at DESC
            """)
            assignments = cursor.fetchall()

        except Exception:
            app.logger.exception("Failed to load assignments")

        # EXISTING SUBMISSIONS
        if selected_assign_id:
            try:
                cursor.execute("""
                    SELECT s.*, u.name, a.max_marks
                    FROM assignment_submissions AS s
                    JOIN users AS u ON s.student_id = u.id
                    JOIN assignments AS a ON s.assignment_id = a.id
                    WHERE s.assignment_id = %s
                """, (selected_assign_id,))

                submissions = cursor.fetchall()

            except Exception:
                app.logger.exception("Failed to load submissions")

        # EXISTING QUIZZES
        try:
            cursor.execute("""
                SELECT *
                FROM quizzes
                ORDER BY created_at DESC
            """)
            admin_quizzes = cursor.fetchall()

        except Exception:
            app.logger.exception("Failed to load quizzes")

        # STUDY MATERIALS
        try:
            cursor.execute("""
                SELECT id, course_code, title, description,
                       original_filename, uploaded_at
                FROM study_materials
                ORDER BY uploaded_at DESC, id DESC
            """)
            study_material_records = cursor.fetchall()
        except Exception:
            app.logger.exception("Failed to load study materials")

    except Exception:
        app.logger.exception("Error loading admin portal")
        flash(
            "Could not load admin portal data. "
            "Check the Flask terminal for details.",
            "danger"
        )

    finally:
        cursor.close()
        conn.close()

    return render_template(
        'admin_portal.html',
        students=students,
        assignments=assignments,
        submissions=submissions,
        selected_assign_id=selected_assign_id,
        admin_quizzes=admin_quizzes,
        datetime=datetime,
        current_date=current_date,
        phase2_courses=phase2_courses,
        phase2_students=phase2_students,
        selected_phase2_course=selected_phase2_course,
        selected_phase2_date=selected_phase2_date,
        assignment_courses=assignment_courses,
        study_material_records=study_material_records,
        study_material_courses=STUDY_MATERIAL_COURSES
    )

@app.route('/admin/save_attendance', methods=['POST'])
def save_attendance():
    if 'user_id' not in session or session['role'] != 'admin':
        return redirect(url_for('login'))
        
    course_code = request.form['course_code']
    date = request.form['date']
    marked_by = session['name']
    
    conn = get_db_connection()
    if conn is None:
        flash("Database Connection Failed!", "danger")
        return redirect(url_for("login"))
    cursor = conn.cursor()
    cursor.execute("SELECT id FROM users WHERE role = 'student'")
    students = cursor.fetchall()
    
    for student in students:
        sid = str(student['id'])
        status = 'P' if f"present_{sid}" in request.form else 'A'
        cursor.execute("""
            INSERT INTO attendance_phase1 (student_id, course_code, status, marked_by, attendance_date)
            VALUES (%s, %s, %s, %s, %s)
        """, (sid, course_code, status, marked_by, date))
        
    conn.commit()
    cursor.close()
    conn.close()
    flash("Daily Attendance saved successfully!", "success")
    return redirect(url_for('admin_portal'))


@app.route('/admin/phase2-attendance/save', methods=['POST'])
def save_phase2_attendance():

    if 'user_id' not in session or session.get('role') != 'admin':
        return redirect(url_for('login'))

    course_code = request.form.get('course_code', '').strip()
    attendance_date = request.form.get('attendance_date', '').strip()

    allowed_courses = {
        "CSD0201",
        "CSE0212[T]",
        "CSE0212[P]",
        "CSE0213[T]",
        "CSE0213[P]",
        "CSL0203[T]",
        "CSL0203[P]",
        "AP0201"
    }

    if course_code not in allowed_courses:
        flash("Invalid Phase-2 course selected.", "danger")
        return redirect(url_for('admin_portal'))

    try:
        date.fromisoformat(attendance_date)
    except (ValueError, TypeError):
        flash("Invalid attendance date.", "danger")
        return redirect(url_for('admin_portal'))

    conn = get_db_connection()

    if conn is None:
        flash("Database connection failed!", "danger")
        return redirect(url_for('admin_portal'))

    cursor = conn.cursor()

    try:
        # Verify the actual database being used.
        cursor.execute("SELECT DATABASE() AS db_name")
        db_info = cursor.fetchone()
        app.logger.info("Attendance database: %s", db_info)

        # Explicitly use the database shown in MySQL Workbench.
        cursor.execute("""
            SELECT id
            FROM student_portal.users
            WHERE role = 'student'
        """)
        students = cursor.fetchall()

        if not students:
            flash("No students found in student_portal.users.", "warning")
            return redirect(url_for(
                'admin_portal',
                attendance_tab='phase2_attendance',
                phase2_course_code=course_code,
                phase2_date=attendance_date
            ))

        marked_by = session.get('name', 'Admin')
        inserted = 0
        updated = 0

        for student in students:
            student_id = student['id']

            status = (
                'P'
                if request.form.get(f'present_{student_id}') == '1'
                else 'A'
            )

            cursor.execute("""
                SELECT attendance_id
                FROM student_portal.phase2_attendance
                WHERE student_id = %s
                  AND course_code = %s
                  AND attendance_date = %s
                LIMIT 1
            """, (student_id, course_code, attendance_date))

            existing = cursor.fetchone()

            if existing:
                cursor.execute("""
                    UPDATE student_portal.phase2_attendance
                    SET status = %s,
                        marked_by = %s
                    WHERE attendance_id = %s
                """, (
                    status,
                    marked_by,
                    existing['attendance_id']
                ))
                updated += 1

            else:
                cursor.execute("""
                    INSERT INTO student_portal.phase2_attendance
                    (student_id, course_code, status,
                     marked_by, attendance_date)
                    VALUES (%s, %s, %s, %s, %s)
                """, (
                    student_id,
                    course_code,
                    status,
                    marked_by,
                    attendance_date
                ))
                inserted += 1

        conn.commit()

        # Verify the records after committing.
        cursor.execute("""
            SELECT COUNT(*) AS total
            FROM student_portal.phase2_attendance
            WHERE course_code = %s
              AND attendance_date = %s
        """, (course_code, attendance_date))

        result = cursor.fetchone()
        total = result['total']

        app.logger.info(
            "Phase-2 attendance: course=%s date=%s inserted=%s "
            "updated=%s verified_records=%s",
            course_code, attendance_date, inserted, updated, total
        )

        flash(
            f"Attendance saved. New records: {inserted}, "
            f"updated: {updated}, verified records: {total}.",
            "success"
        )

    except Exception:
        conn.rollback()
        app.logger.exception("Phase-2 attendance save failed")
        flash("Attendance save failed. Check the Flask terminal.", "danger")

    finally:
        cursor.close()
        conn.close()

    return redirect(url_for(
        'admin_portal',
        attendance_tab='phase2_attendance',
        phase2_course_code=course_code,
        phase2_date=attendance_date
    ))

@app.route('/admin/create_assignment', methods=['POST'])
def create_assignment():
    if 'user_id' not in session or session['role'] != 'admin':
        return redirect(url_for('login'))
        
    title = request.form['title']
    course_code = request.form['course_code']
    max_marks = request.form['max_marks']
    deadline = request.form['deadline']
    description = request.form['description']
    
    conn = get_db_connection()
    if conn is None:
        flash("Database Connection Failed!", "danger")
        return redirect(url_for("login"))
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO assignments (title, course_code, description, max_marks, deadline)
        VALUES (%s, %s, %s, %s, %s)
    """, (title, course_code, description, max_marks, deadline))
    conn.commit()
    cursor.close()
    conn.close()
    
    flash("New Assignment published!", "success")
    return redirect(url_for('admin_portal'))
@app.route('/assignment/<int:assignment_id>/task')
def view_assignment_task(assignment_id):
    if 'user_id' not in session or session.get('role') != 'student':
        return redirect(url_for('login'))

    conn = get_db_connection()

    if conn is None:
        flash("Database Connection Failed!", "danger")
        return redirect(url_for('student_assignments'))

    cursor = conn.cursor()

    try:
        cursor.execute("""
            SELECT id, title, course_code, description, max_marks, deadline
            FROM assignments
            WHERE id = %s
        """, (assignment_id,))

        assignment = cursor.fetchone()

        if not assignment:
            flash("Assignment not found.", "warning")
            return redirect(url_for('student_assignments'))

        return render_template(
            'assignment_task.html',
            assignment=assignment
        )

    except Exception:
        app.logger.exception("Unable to load assignment task")
        flash("Could not load assignment details.", "danger")
        return redirect(url_for('student_assignments'))

    finally:
        cursor.close()
        conn.close()
@app.route('/admin/grade_submission', methods=['POST'])
def grade_submission():
    if 'user_id' not in session or session['role'] != 'admin':
        return redirect(url_for('login'))
        
    submission_id = request.form['submission_id']
    marks = request.form['marks']
    assign_id = request.form['assign_id']
    
    conn = get_db_connection()
    if conn is None:
         flash("Database Connection Failed!", "danger")
         return redirect(url_for("login"))
    cursor = conn.cursor()
    cursor.execute("UPDATE assignment_submissions SET marks_awarded = %s WHERE submission_id = %s", (marks, submission_id))
    conn.commit()
    cursor.close()
    conn.close()
    
    flash("Grade updated!", "success")
    return redirect(url_for('admin_portal', assign_id=assign_id))

# ==========================================
# --- QUIZ MODULE (STUDENT & ADMIN) ---
# ==========================================

@app.route('/quizzes')
def quiz_dashboard():
    if 'user_id' not in session or session['role'] != 'student':
        return redirect(url_for('login'))

    conn = get_db_connection()
    cursor = conn.cursor()

    # Fetch all active quizzes
    cursor.execute("SELECT * FROM quizzes WHERE is_active = TRUE")
    quizzes = cursor.fetchall()

    # Check which quizzes the student has already submitted
    for quiz in quizzes:
        cursor.execute("""
            SELECT score, total_questions 
            FROM quiz_submissions 
            WHERE quiz_id = %s AND student_id = %s
        """, (quiz['id'], session['user_id']))
        submission = cursor.fetchone()
        
        if submission:
            quiz['has_submitted'] = True
            quiz['score'] = submission['score']
            quiz['total_questions'] = submission['total_questions']
        else:
            quiz['has_submitted'] = False

    cursor.close()
    conn.close()
    return render_template('quiz.html', view='list', quizzes=quizzes)


@app.route('/quizzes/<int:quiz_id>')
def take_quiz(quiz_id):
    if 'user_id' not in session or session['role'] != 'student':
        return redirect(url_for('login'))

    conn = get_db_connection()
    cursor = conn.cursor()

    # Security check: Ensure student hasn't already submitted this quiz
    cursor.execute("SELECT id FROM quiz_submissions WHERE quiz_id = %s AND student_id = %s", (quiz_id, session['user_id']))
    if cursor.fetchone():
        flash("You have already submitted this quiz. You cannot take it twice.", "danger")
        return redirect(url_for('quiz_dashboard'))

    # Fetch quiz details
    cursor.execute("SELECT * FROM quizzes WHERE id = %s", (quiz_id,))
    quiz = cursor.fetchone()

    # Fetch questions (excluding the correct answer so it isn't sent to the browser)
    cursor.execute("SELECT id, question_text, opt_a, opt_b, opt_c, opt_d FROM questions WHERE quiz_id = %s", (quiz_id,))
    questions = cursor.fetchall()

    cursor.close()
    conn.close()
    return render_template('take_quiz.html', quiz=quiz, questions=questions)


@app.route('/quizzes/<int:quiz_id>/submit', methods=['POST'])
def submit_quiz(quiz_id):
    if 'user_id' not in session or session['role'] != 'student':
        return redirect(url_for('login'))

    conn = get_db_connection()
    cursor = conn.cursor()

    # Fetch correct answers to grade the test
    cursor.execute("SELECT id, correct_opt FROM questions WHERE quiz_id = %s", (quiz_id,))
    questions = cursor.fetchall()

    score = 0
    total_questions = len(questions)

    # Loop through each question and check the submitted answer
    for q in questions:
        student_answer = request.form.get(f"q_{q['id']}")
        if student_answer == q['correct_opt']:
            score += 1

    # Save final score to database
    cursor.execute("""
        INSERT INTO quiz_submissions (quiz_id, student_id, score, total_questions)
        VALUES (%s, %s, %s, %s)
    """, (quiz_id, session['user_id'], score, total_questions))

    conn.commit()
    cursor.close()
    conn.close()

    flash("Quiz submitted successfully! Marks will be displayed once the Admin releases them.", "success")
    return redirect(url_for('quiz_dashboard'))


@app.route('/admin/create_quiz', methods=['POST'])
def admin_create_quiz():
    if 'user_id' not in session or session['role'] != 'admin':
        return redirect(url_for('login'))

    title = request.form['title']
    course_code = request.form['course_code']

    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("INSERT INTO quizzes (title, course_code) VALUES (%s, %s)", (title, course_code))
    conn.commit()
    cursor.close()
    conn.close()

    flash("Quiz Framework created! You can now add questions to it via the database.", "success")
    return redirect(url_for('admin_portal'))


@app.route('/admin/toggle_quiz_results', methods=['POST'])
def admin_toggle_quiz_results():
    if 'user_id' not in session or session['role'] != 'admin':
        return redirect(url_for('login'))

    quiz_id = request.form['quiz_id']

    conn = get_db_connection()
    cursor = conn.cursor()
    
    # Toggle the boolean true/false
    cursor.execute("UPDATE quizzes SET results_released = NOT results_released WHERE id = %s", (quiz_id,))
    conn.commit()
    cursor.close()
    conn.close()

    flash("Quiz marks visibility updated for students!", "success")
    return redirect(url_for('admin_portal'))
@app.route('/admin/add_question', methods=['POST'])
def admin_add_question():
    if 'user_id' not in session or session['role'] != 'admin':
        return redirect(url_for('login'))

    quiz_id = request.form['quiz_id']
    question_text = request.form['question_text']
    opt_a = request.form['opt_a']
    opt_b = request.form['opt_b']
    opt_c = request.form['opt_c']
    opt_d = request.form['opt_d']
    correct_opt = request.form['correct_opt']

    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO questions (quiz_id, question_text, opt_a, opt_b, opt_c, opt_d, correct_opt)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
    """, (quiz_id, question_text, opt_a, opt_b, opt_c, opt_d, correct_opt))
    conn.commit()
    cursor.close()
    conn.close()

    flash("Question added to the quiz successfully!", "success")
    return redirect(url_for('admin_portal'))



# =========================================================
# STUDY MATERIALS — SUPABASE STORAGE
# =========================================================
@app.route("/admin/study-materials/upload", methods=["POST"])
def admin_upload_study_material():
    if "user_id" not in session or session.get("role") != "admin":
        return redirect(url_for("login"))

    course_code = request.form.get("course_code", "").strip()
    title = request.form.get("title", "").strip()
    description = request.form.get("description", "").strip()
    pdf_file = request.files.get("pdf_file")

    if course_code not in STUDY_MATERIAL_COURSES:
        flash("Please select a valid course.", "danger")
        return redirect(url_for("admin_portal"))
    if not title or not pdf_file or not pdf_file.filename:
        flash("Course, title and PDF file are required.", "warning")
        return redirect(url_for("admin_portal"))
    if not pdf_file.filename.lower().endswith(".pdf"):
        flash("Only PDF files are allowed.", "danger")
        return redirect(url_for("admin_portal"))

    file_bytes = pdf_file.read()
    if not file_bytes.startswith(b"%PDF-"):
        flash("The selected file is not a valid PDF.", "danger")
        return redirect(url_for("admin_portal"))
    if not file_bytes or len(file_bytes) > 50 * 1024 * 1024:
        flash("PDF must be 50 MB or smaller.", "danger")
        return redirect(url_for("admin_portal"))

    storage = get_supabase_client()
    if storage is None:
        flash("Supabase credentials are missing on the server.", "danger")
        return redirect(url_for("admin_portal"))

    original_filename = secure_filename(pdf_file.filename) or "study-material.pdf"
    # Remove square brackets from the storage folder name
    safe_course_folder = secure_filename(
        course_code.replace("[", "").replace("]", "")
    )

    storage_path = f"{safe_course_folder}/{uuid4().hex}_{original_filename}"
    conn = get_db_connection()
    if conn is None:
        flash("Database connection failed.", "danger")
        return redirect(url_for("admin_portal"))
    cursor = conn.cursor()
    try:
        storage.storage.from_(SUPABASE_BUCKET).upload(
            path=storage_path,
            file=file_bytes,
            file_options={"content-type": "application/pdf", "upsert": "false"}
        )
        cursor.execute("""
            INSERT INTO study_materials
                (course_code, title, description, original_filename, storage_path, uploaded_by)
            VALUES (%s, %s, %s, %s, %s, %s)
        """, (course_code, title, description or None, original_filename,
              storage_path, session["user_id"]))
        flash("Study material uploaded successfully.", "success")
    except Exception:
        app.logger.exception("Study material upload failed")
        try:
            storage.storage.from_(SUPABASE_BUCKET).remove([storage_path])
        except Exception:
            app.logger.exception("Storage cleanup failed after upload error")
        flash("Could not upload the PDF. Check server logs.", "danger")
    finally:
        cursor.close()
        conn.close()
    return redirect(url_for("admin_portal", tab="study_materials"))


@app.route("/admin/study-materials/<int:material_id>/delete", methods=["POST"])
def admin_delete_study_material(material_id):
    if "user_id" not in session or session.get("role") != "admin":
        return redirect(url_for("login"))
    storage = get_supabase_client()
    if storage is None:
        flash("Supabase credentials are missing on the server.", "danger")
        return redirect(url_for("admin_portal", tab="study_materials"))
    conn = get_db_connection()
    if conn is None:
        flash("Database connection failed.", "danger")
        return redirect(url_for("admin_portal", tab="study_materials"))
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT storage_path FROM study_materials WHERE id = %s", (material_id,))
        row = cursor.fetchone()
        if not row:
            flash("Study material not found.", "warning")
            return redirect(url_for("admin_portal", tab="study_materials"))
        storage.storage.from_(SUPABASE_BUCKET).remove([row["storage_path"]])
        cursor.execute("DELETE FROM study_materials WHERE id = %s", (material_id,))
        flash("Study material deleted successfully.", "success")
    except Exception:
        app.logger.exception("Study material deletion failed")
        flash("Could not delete the study material.", "danger")
    finally:
        cursor.close()
        conn.close()
    return redirect(url_for("admin_portal", tab="study_materials"))


@app.route("/study-materials/<int:material_id>/download")
def download_study_material(material_id):
    if "user_id" not in session or session.get("role") != "student":
        return redirect(url_for("login"))
    conn = get_db_connection()
    if conn is None:
        flash("Database connection failed.", "danger")
        return redirect(url_for("home"))
    cursor = conn.cursor()
    try:
        cursor.execute(
            "SELECT storage_path FROM study_materials WHERE id = %s",
            (material_id,)
        )
        row = cursor.fetchone()
    finally:
        cursor.close()
        conn.close()
    if not row:
        flash("Study material not found.", "warning")
        return redirect(url_for("lms"))
    storage = get_supabase_client()
    if storage is None:
        flash("Study material storage is unavailable.", "danger")
        return redirect(url_for("lms"))
    try:
        result = storage.storage.from_(SUPABASE_BUCKET).create_signed_url(
            row["storage_path"], 900
        )
        signed_url = result.get("signedURL") or result.get("signedUrl")
        if not signed_url:
            raise RuntimeError("No signed URL returned by Supabase.")
        return redirect(signed_url)
    except Exception:
        app.logger.exception("Signed PDF URL creation failed")
        flash("Could not open this PDF. Please try again.", "danger")
        return redirect(url_for("lms"))


if __name__ == "__main__":
    app.run(debug=False)
