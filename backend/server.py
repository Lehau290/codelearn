"""
CodeLearn C++ - Full Backend API & Static Web Server
File: backend/server.py
"""
import os
import sys

# Force UTF-8 encoding on Windows console
if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import json
import mimetypes
import urllib.parse
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from datetime import datetime, timedelta
import uuid
import hashlib

# Add root directory to sys.path
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from backend.database import get_connection, init_db, checkpoint_db, hash_password, verify_password
from backend.auth import (
    get_user_from_token,
    register_user,
    authenticate_user,
    delete_session
)
from backend.compiler import compile_and_run, evaluate_exercise, get_compiler_version, get_ai_mentor_reply, normalize_text
import time
import threading
import atexit
import signal

PORT = int(os.environ.get("PORT", 5000))
MAX_BODY_BYTES = 10 * 1024 * 1024  # 10 MB maximum request payload

class SimpleRateLimiter:
    """Sliding-window IP rate limiter to mitigate DoS & brute-force attacks."""
    def __init__(self):
        self._history = {}
        self._lock = threading.Lock()

    def is_allowed(self, key: str, max_requests: int, window_seconds: int) -> tuple[bool, int]:
        now = time.time()
        with self._lock:
            records = self._history.get(key, [])
            cutoff = now - window_seconds
            valid_records = [t for t in records if t > cutoff]
            if len(valid_records) >= max_requests:
                oldest = valid_records[0]
                retry_after = max(1, int(oldest + window_seconds - now))
                self._history[key] = valid_records
                return False, retry_after
            valid_records.append(now)
            self._history[key] = valid_records
            if len(self._history) > 500:
                stale_keys = [k for k, v in self._history.items() if not v or v[-1] < cutoff]
                for k in stale_keys:
                    del self._history[k]
            return True, 0

rate_limiter = SimpleRateLimiter()

class CodeLearnHandler(SimpleHTTPRequestHandler):
    """Handles both REST API endpoints (/api/*) and static files."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=BASE_DIR, **kwargs)

    # ---------------------------------------------------------
    # Helper Utilities
    # ---------------------------------------------------------
    def end_headers(self):
        """Adds security and no-cache headers so browser always receives latest code."""
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        if not getattr(self, "path", "").startswith("/api/"):
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
            self.send_header("Pragma", "no-cache")
            self.send_header("Expires", "0")
        super().end_headers()

    def send_cors_headers(self):
        """Sends permissive CORS headers."""
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Requested-With")

    def do_OPTIONS(self):
        """Handles CORS preflight requests."""
        self.send_response(204)
        self.send_cors_headers()
        self.end_headers()

    def send_json(self, status_code: int, data: dict | list):
        """Sends a JSON response with status and CORS."""
        response_bytes = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(response_bytes)))
        self.send_cors_headers()
        self.end_headers()
        self.wfile.write(response_bytes)

    def read_json_body(self) -> dict | None:
        """Parses JSON request body safely with payload size limit."""
        content_length_str = self.headers.get("Content-Length", "0")
        try:
            content_length = int(content_length_str)
        except ValueError:
            return {}
        if content_length <= 0:
            return {}
        if content_length > MAX_BODY_BYTES:
            return None  # Exceeds max payload limit
        try:
            body = self.rfile.read(content_length).decode("utf-8")
            return json.loads(body)
        except Exception:
            return {}

    def get_auth_user(self) -> dict | None:
        """Extracts user from Authorization: Bearer <token> or ?token=<token>."""
        auth_header = self.headers.get("Authorization", "")
        token = ""
        if auth_header.startswith("Bearer "):
            token = auth_header[7:].strip()
        else:
            # Check URL query param
            query = urllib.parse.urlparse(self.path).query
            params = urllib.parse.parse_qs(query)
            token = params.get("token", [""])[0]

        if not token:
            return None
        return get_user_from_token(token)

    # ---------------------------------------------------------
    # Routing: GET
    # ---------------------------------------------------------
    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)

        # Route /api/*
        if path.startswith("/api/"):
            try:
                return self.handle_api_get(path, query)
            except Exception as e:
                return self.send_json(500, {"error": f"Lỗi máy chủ nội bộ: {str(e)}"})

        # Block direct static access to sensitive backend/config/db/source files
        lower_path = urllib.parse.unquote(path).lower()
        blocked_prefixes = ("/backend/", "/.git", "/__pycache__", "/.env")
        blocked_exts = (".py", ".db", ".db-wal", ".db-shm", ".sqlite", ".sql", ".log", ".bat")
        if (
            any(lower_path.startswith(p) for p in blocked_prefixes)
            or lower_path.endswith(blocked_exts)
            or "config.json" in lower_path
        ):
            return self.send_json(403, {"error": "Truy cập bị từ chối."})

        # Serve index.html or home.html on root
        if path == "/" or path == "":
            self.path = "/home.html"

        if path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return

        return super().do_GET()

    def handle_api_get(self, path: str, query: dict):
        user = self.get_auth_user()
        user_id = user["id"] if user else None

        # 1. Health check & compiler info
        if path == "/api/health":
            return self.send_json(200, {
                "status": "online",
                "compiler": get_compiler_version(),
                "time": datetime.now().isoformat()
            })

        # API Documentation & Capabilities metadata (/api or /api/docs)
        if path in ("/api", "/api/docs"):
            return self.send_json(200, {
                "name": "CodeLearn C++ Backend API",
                "version": "2.1.0",
                "status": "online",
                "compiler": get_compiler_version(),
                "endpoints": [
                    {"method": "GET", "path": "/api/health", "desc": "Kiểm tra trạng thái server & g++"},
                    {"method": "GET", "path": "/api/docs", "desc": "Tài liệu danh sách API"},
                    {"method": "GET", "path": "/api/leaderboard", "desc": "Bảng vàng thi đua học viên thực tế"},
                    {"method": "POST", "path": "/api/auth/register", "desc": "Đăng ký tài khoản mới"},
                    {"method": "POST", "path": "/api/auth/login", "desc": "Đăng nhập và nhận session token"},
                    {"method": "POST", "path": "/api/auth/logout", "desc": "Đăng xuất khỏi hệ thống"},
                    {"method": "GET", "path": "/api/auth/me", "desc": "Lấy thông tin người dùng hiện tại"},
                    {"method": "GET", "path": "/api/lessons", "desc": "Danh sách bài học kèm tiến độ cá nhân"},
                    {"method": "GET", "path": "/api/lessons/{id}", "desc": "Chi tiết lý thuyết, code mẫu và bài tập"},
                    {"method": "POST", "path": "/api/compile", "desc": "Biên dịch và chạy mã C++ an toàn qua g++"},
                    {"method": "POST", "path": "/api/submit-exercise", "desc": "Nộp bài tập và chấm điểm tự động"},
                    {"method": "POST", "path": "/api/ai/ask", "desc": "Trợ lý AI Trợ giảng C++ hỗ trợ học viên"},
                    {"method": "GET/POST", "path": "/api/progress", "desc": "Xem và lưu tiến độ học tập"},
                    {"method": "GET/PUT", "path": "/api/user/profile", "desc": "Cập nhật hồ sơ & ảnh đại diện"},
                    {"method": "PUT", "path": "/api/user/password", "desc": "Đổi mật khẩu người dùng"},
                    {"method": "GET/POST/PUT/DELETE", "path": "/api/admin/*", "desc": "Quản trị bài học, người dùng và CSDL"}
                ]
            })

        # 2. Leaderboard (/api/leaderboard)
        if path == "/api/leaderboard":
            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("""
                SELECT 
                    u.id, 
                    u.username, 
                    u.full_name, 
                    u.avatar, 
                    u.role,
                    u.created_at,
                    COALESCE(SUM(p.score), 0) AS total_score,
                    COUNT(CASE WHEN p.status = 'completed' THEN 1 END) AS completed_lessons,
                    MAX(p.updated_at) AS last_active
                FROM users u
                LEFT JOIN progress p ON u.id = p.user_id
                GROUP BY u.id
                ORDER BY total_score DESC, completed_lessons DESC, u.created_at ASC
                LIMIT 50
            """)
            rows = cursor.fetchall()
            leaderboard = []
            for idx, r in enumerate(rows, 1):
                completed = r["completed_lessons"]
                if completed >= 10:
                    rank_title = "C++ Master"
                elif completed >= 5:
                    rank_title = "Lập trình viên C++"
                elif completed >= 2:
                    rank_title = "Coder Tập sự"
                else:
                    rank_title = "Học viên Mới"

                streak = max(1, completed) if completed > 0 else 0
                leaderboard.append({
                    "rank": idx,
                    "id": r["id"],
                    "username": r["username"],
                    "fullName": r["full_name"] or r["username"],
                    "avatar": r["avatar"] or "",
                    "role": r["role"],
                    "rankTitle": rank_title,
                    "points": int(r["total_score"]),
                    "completedLessons": completed,
                    "streak": streak,
                    "isCurrentUser": (user_id == r["id"]) if user_id else False
                })
            conn.close()
            return self.send_json(200, {
                "leaderboard": leaderboard,
                "total": len(leaderboard),
                "generatedAt": datetime.now().isoformat()
            })

        # 3. Current user (/api/auth/me)
        if path == "/api/auth/me":
            if not user:
                return self.send_json(401, {"error": "Chưa đăng nhập hoặc phiên làm việc đã hết hạn."})
            return self.send_json(200, {"user": user})

        # 3b. AI Status & Provider Config (/api/ai/config)
        if path == "/api/ai/config":
            from backend.compiler import get_api_key_from_env_or_config
            provider, key = get_api_key_from_env_or_config()
            return self.send_json(200, {
                "hasApiKey": bool(key),
                "provider": provider or "builtin",
                "model": "Gemini 1.5/2.0 Flash" if provider == "gemini" else ("GPT-4o Mini / Llama" if provider in ("openai", "groq") else "CodeLearn C++ Neural Tutor")
            })

        # 3c. Get AI Chat History (/api/ai/history)
        if path == "/api/ai/history":
            if not user_id:
                return self.send_json(200, {"messages": []})
            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("""
                SELECT id, role, content, persona, code_snippet, lesson_id, created_at
                FROM ai_chat_messages
                WHERE user_id = ?
                ORDER BY created_at ASC
                LIMIT 50
            """, (user_id,))
            rows = [dict(r) for r in cursor.fetchall()]
            conn.close()
            return self.send_json(200, {"messages": rows})

        # 3d. VNOI Real Articles API (/api/vnoi/articles)
        if path == "/api/vnoi/articles":
            category = query.get("category", [None])[0]
            search_q = query.get("q", [None])[0]
            try:
                conn = get_connection()
                cursor = conn.cursor()
                sql = "SELECT id, title, category, author, source_url, keywords, summary, updated_at FROM vnoi_real_knowledge WHERE 1=1"
                params = []
                if category:
                    sql += " AND category = ?"
                    params.append(category)
                if search_q:
                    sql += " AND (title LIKE ? OR summary LIKE ? OR keywords LIKE ?)"
                    wildcard = f"%{search_q}%"
                    params.extend([wildcard, wildcard, wildcard])
                sql += " ORDER BY category, title"
                cursor.execute(sql, params)
                rows = [dict(r) for r in cursor.fetchall()]
                for r in rows:
                    try:
                        r["keywords"] = json.loads(r["keywords"])
                    except Exception:
                        pass
                conn.close()
                return self.send_json(200, {
                    "count": len(rows),
                    "source": "VNOI Wiki Official Repository",
                    "articles": rows
                })
            except Exception as e:
                return self.send_json(500, {"error": f"Lỗi truy vấn dữ liệu VNOI: {str(e)}"})

        # 4. All lessons (/api/lessons)
        if path == "/api/lessons":
            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM lessons ORDER BY order_num ASC")
            lessons_rows = cursor.fetchall()

            # If user is logged in, attach progress
            user_progress = {}
            if user_id:
                cursor.execute("SELECT lesson_id, status, score FROM progress WHERE user_id = ?", (user_id,))
                for prow in cursor.fetchall():
                    user_progress[prow["lesson_id"]] = {
                        "status": prow["status"],
                        "score": prow["score"]
                    }

            result = []
            for r in lessons_rows:
                lid = r["id"]
                item = {
                    "id": lid,
                    "title": r["title"],
                    "chapter": r["chapter"],
                    "description": r["description"],
                    "level": r["level"],
                    "duration": r["duration"],
                    "content": r["content"] or "",
                    "theory": r["content"] or "",
                    "example": r["example"] or "",
                    "starterCode": r["starter_code"] or "",
                    "exerciseTitle": r["exercise_title"] or "",
                    "exerciseDescription": r["exercise_description"] or "",
                    "order": r["order_num"],
                    "createdAt": r["created_at"]
                }
                if user_id and lid in user_progress:
                    item["userProgress"] = user_progress[lid]
                result.append(item)

            conn.close()
            return self.send_json(200, {"lessons": result})

        # 4. Lesson Comments (/api/lessons/{id}/comments)
        if path.startswith("/api/lessons/") and path.endswith("/comments"):
            lid = path.split("/")[3]
            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("""
                SELECT c.id, c.lesson_id, c.user_id, c.parent_id, c.content, c.created_at,
                       c.status, c.is_pinned,
                       u.username, u.full_name, u.avatar, u.role
                FROM comments c
                JOIN users u ON c.user_id = u.id
                WHERE c.lesson_id = ? AND (c.status IS NULL OR c.status != 'hidden')
                ORDER BY c.is_pinned DESC, c.created_at DESC
                LIMIT 100
            """, (lid,))
            comments = [dict(r) for r in cursor.fetchall()]
            conn.close()
            return self.send_json(200, {"comments": comments, "total": len(comments)})

        # 4a. Public Announcements (/api/announcements)
        if path == "/api/announcements":
            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT id, title, content, type, is_active, created_at FROM announcements WHERE is_active = 1 ORDER BY created_at DESC LIMIT 20")
            announcements = [dict(r) for r in cursor.fetchall()]
            conn.close()
            return self.send_json(200, {"announcements": announcements, "total": len(announcements)})

        # 5. Single lesson (/api/lessons/<id>)
        if path.startswith("/api/lessons/"):
            lesson_id = path[len("/api/lessons/"):].strip()
            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM lessons WHERE id = ?", (lesson_id,))
            lesson = cursor.fetchone()

            if not lesson:
                digits = "".join(ch for ch in lesson_id if ch.isdigit())
                if digits:
                    padded_id = f"lesson-{int(digits):02d}"
                    order_val = int(digits)
                    cursor.execute("SELECT * FROM lessons WHERE id = ? OR order_num = ?", (padded_id, order_val))
                    lesson = cursor.fetchone()

            if not lesson:
                conn.close()
                return self.send_json(404, {"error": "Không tìm thấy bài học."})

            lesson_id = lesson["id"]

            # Fetch 3 exercises
            cursor.execute("SELECT * FROM exercises WHERE lesson_id = ? ORDER BY order_num ASC", (lesson_id,))
            ex_rows = cursor.fetchall()
            exercises = []
            for ex in ex_rows:
                exercises.append({
                    "id": ex["id"],
                    "title": ex["title"],
                    "level": ex["level"],
                    "difficulty": ex["difficulty"],
                    "points": ex["points"],
                    "description": ex["description"],
                    "starterCode": ex["starter_code"],
                    "expectedOutput": ex["expected_output"],
                    "hint": ex["hint"],
                    "testKeywords": json.loads(ex["test_keywords"] or "[]"),
                    "order": ex["order_num"]
                })

            # User progress for this lesson
            prog = None
            if user_id:
                cursor.execute("SELECT * FROM progress WHERE user_id = ? AND lesson_id = ?", (user_id, lesson_id))
                prow = cursor.fetchone()
                if prow:
                    prog = {
                        "status": prow["status"],
                        "code": prow["code"],
                        "score": prow["score"],
                        "comprehensionLevel": prow["comprehension_level"],
                        "completedAt": prow["completed_at"]
                    }

            conn.close()
            return self.send_json(200, {
                "lesson": {
                    "id": lesson["id"],
                    "title": lesson["title"],
                    "chapter": lesson["chapter"],
                    "description": lesson["description"],
                    "level": lesson["level"],
                    "duration": lesson["duration"],
                    "content": lesson["content"],
                    "example": lesson["example"],
                    "exerciseTitle": lesson["exercise_title"],
                    "exerciseDescription": lesson["exercise_description"],
                    "starterCode": lesson["starter_code"],
                    "order": lesson["order_num"],
                    "exercises": exercises,
                    "progress": prog
                }
            })

        # 5. User progress (/api/progress)
        if path == "/api/progress":
            if not user:
                return self.send_json(401, {"error": "Cần đăng nhập để xem tiến độ."})
            conn = get_connection()
            cursor = conn.cursor()

            cursor.execute("SELECT COUNT(*) as total FROM lessons")
            total_lessons = cursor.fetchone()["total"]

            cursor.execute("SELECT * FROM progress WHERE user_id = ?", (user_id,))
            all_prog = cursor.fetchall()

            completed_count = sum(1 for p in all_prog if p["status"] == "completed")
            started_count = len(all_prog)
            scores = [p["score"] for p in all_prog if p["score"] > 0]
            avg_score = round(sum(scores) / len(scores), 1) if scores else 0
            percent = round((completed_count / total_lessons * 100), 1) if total_lessons > 0 else 0

            lesson_dict = {}
            for p in all_prog:
                lesson_dict[p["lesson_id"]] = {
                    "status": p["status"],
                    "score": p["score"],
                    "code": p["code"],
                    "comprehensionLevel": p["comprehension_level"],
                    "completedAt": p["completed_at"]
                }

            conn.close()
            return self.send_json(200, {
                "stats": {
                    "totalLessons": total_lessons,
                    "completedCount": completed_count,
                    "startedCount": started_count,
                    "progressPercent": percent,
                    "averageScore": avg_score
                },
                "lessons": lesson_dict
            })

        # 6. User Profile (/api/user/profile)
        if path == "/api/user/profile":
            if not user:
                return self.send_json(401, {"error": "Cần đăng nhập."})
            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT COUNT(*) as total FROM lessons")
            total_lessons = cursor.fetchone()["total"]
            cursor.execute("SELECT COUNT(*) as completed FROM progress WHERE user_id = ? AND status = 'completed'", (user_id,))
            completed = cursor.fetchone()["completed"]
            cursor.execute("SELECT AVG(score) as avg_score FROM progress WHERE user_id = ? AND score > 0", (user_id,))
            avg_row = cursor.fetchone()
            avg_score = round(avg_row["avg_score"], 1) if avg_row["avg_score"] else 0

            conn.close()
            return self.send_json(200, {
                "user": user,
                "stats": {
                    "completedLessons": completed,
                    "totalLessons": total_lessons,
                    "percent": round(completed / total_lessons * 100, 1) if total_lessons else 0,
                    "averageScore": avg_score
                }
            })

        # 7. Admin Statistics (/api/admin/stats)
        if path == "/api/admin/stats":
            if not user or user["role"] != "admin":
                return self.send_json(403, {"error": "Chỉ dành cho Quản trị viên."})
            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT COUNT(*) as count FROM users")
            total_users = cursor.fetchone()["count"]
            cursor.execute("SELECT COUNT(*) as count FROM lessons")
            total_lessons = cursor.fetchone()["count"]
            cursor.execute("SELECT COUNT(*) as count FROM progress WHERE status = 'completed'")
            total_completed = cursor.fetchone()["count"]
            cursor.execute("SELECT COUNT(*) as count FROM submissions")
            total_submissions = cursor.fetchone()["count"]

            conn.close()
            return self.send_json(200, {
                "totalUsers": total_users,
                "totalLessons": total_lessons,
                "totalCompleted": total_completed,
                "totalSubmissions": total_submissions
            })

        # 7b. Admin Analytics (/api/admin/analytics)
        if path == "/api/admin/analytics":
            if not user or user["role"] != "admin":
                return self.send_json(403, {"error": "Chỉ dành cho Quản trị viên."})
            conn = get_connection()
            cursor = conn.cursor()

            cursor.execute("SELECT COUNT(*) as count FROM users")
            total_users = cursor.fetchone()["count"]
            cursor.execute("SELECT COUNT(*) as count FROM lessons")
            total_lessons = cursor.fetchone()["count"]
            cursor.execute("SELECT COUNT(*) as count FROM submissions")
            total_submissions = cursor.fetchone()["count"]
            cursor.execute("SELECT COUNT(*) as count FROM ai_chat_messages")
            total_ai_chats = cursor.fetchone()["count"]

            cursor.execute("SELECT AVG(score) as avg_score, SUM(CASE WHEN passed = 1 THEN 1 ELSE 0 END) as passed_cnt FROM submissions")
            sub_stats = cursor.fetchone()
            avg_score = round(sub_stats["avg_score"] or 0, 1)
            passed_cnt = sub_stats["passed_cnt"] or 0
            pass_rate = round((passed_cnt / total_submissions * 100), 1) if total_submissions > 0 else 0

            cursor.execute("""
                SELECT l.chapter, COUNT(DISTINCT l.id) as total_lessons,
                       COUNT(DISTINCT CASE WHEN p.status = 'completed' THEN p.lesson_id END) as completed_lessons
                FROM lessons l
                LEFT JOIN progress p ON l.id = p.lesson_id
                GROUP BY l.chapter
                ORDER BY MIN(l.order_num)
            """)
            chapter_rows = cursor.fetchall()
            chapters_data = []
            for cr in chapter_rows:
                tot = cr["total_lessons"]
                comp = cr["completed_lessons"]
                rate = round((comp / (tot * max(1, total_users))) * 100, 1) if tot > 0 else 0
                chapters_data.append({
                    "chapter": cr["chapter"],
                    "totalLessons": tot,
                    "completedLessons": comp,
                    "completionRate": min(100.0, rate)
                })

            cursor.execute("""
                SELECT 
                    SUM(CASE WHEN passed = 1 THEN 1 ELSE 0 END) as passed_cnt,
                    SUM(CASE WHEN passed = 0 AND (output LIKE '%error:%' OR output LIKE '%fatal error:%') THEN 1 ELSE 0 END) as syntax_errors,
                    SUM(CASE WHEN passed = 0 AND output LIKE '%Quá thời gian%' THEN 1 ELSE 0 END) as timeout_errors,
                    SUM(CASE WHEN passed = 0 AND output NOT LIKE '%error:%' AND output NOT LIKE '%fatal error:%' AND output NOT LIKE '%Quá thời gian%' THEN 1 ELSE 0 END) as wrong_answers
                FROM submissions
            """)
            err_row = cursor.fetchone()
            status_breakdown = {
                "passed": err_row["passed_cnt"] or 0,
                "syntax_errors": err_row["syntax_errors"] or 0,
                "wrong_answers": err_row["wrong_answers"] or 0,
                "timeout_errors": err_row["timeout_errors"] or 0
            }

            cursor.execute("""
                SELECT 
                    SUM(CASE WHEN score < 50 THEN 1 ELSE 0 END) as low_score,
                    SUM(CASE WHEN score >= 50 AND score < 80 THEN 1 ELSE 0 END) as mid_score,
                    SUM(CASE WHEN score >= 80 THEN 1 ELSE 0 END) as high_score
                FROM submissions
            """)
            score_row = cursor.fetchone()
            score_distribution = {
                "low": score_row["low_score"] or 0,
                "mid": score_row["mid_score"] or 0,
                "high": score_row["high_score"] or 0
            }

            today = datetime.now()
            activity_days = []
            for i in range(6, -1, -1):
                day_date = today - timedelta(days=i)
                day_str = day_date.strftime("%Y-%m-%d")
                cursor.execute("SELECT COUNT(*) as cnt FROM submissions WHERE submitted_at LIKE ?", (f"{day_str}%",))
                sub_count = cursor.fetchone()["cnt"]
                cursor.execute("SELECT COUNT(*) as cnt FROM ai_chat_messages WHERE created_at LIKE ?", (f"{day_str}%",))
                ai_count = cursor.fetchone()["cnt"]
                activity_days.append({
                    "date": day_date.strftime("%d/%m"),
                    "submissions": sub_count,
                    "aiChats": ai_count
                })

            cursor.execute("""
                SELECT u.id, u.username, u.full_name, u.email,
                       COUNT(s.id) as total_submits,
                       ROUND(AVG(s.score), 1) as avg_score,
                       SUM(CASE WHEN s.passed = 0 THEN 1 ELSE 0 END) as fail_submits
                FROM users u
                LEFT JOIN submissions s ON u.id = s.user_id
                WHERE u.role = 'student'
                GROUP BY u.id
                ORDER BY avg_score ASC, fail_submits DESC
                LIMIT 5
            """)
            at_risk_rows = cursor.fetchall()
            at_risk_students = []
            for r in at_risk_rows:
                at_risk_students.append({
                    "id": r["id"],
                    "username": r["username"],
                    "fullName": r["full_name"],
                    "email": r["email"],
                    "totalSubmits": r["total_submits"] or 0,
                    "avgScore": r["avg_score"] or 0,
                    "failSubmits": r["fail_submits"] or 0
                })

            conn.close()
            return self.send_json(200, {
                "summary": {
                    "totalUsers": total_users,
                    "totalLessons": total_lessons,
                    "totalSubmissions": total_submissions,
                    "totalAiChats": total_ai_chats,
                    "avgScore": avg_score,
                    "passRate": pass_rate
                },
                "chapters": chapters_data,
                "statusBreakdown": status_breakdown,
                "scoreDistribution": score_distribution,
                "activity": activity_days,
                "atRiskStudents": at_risk_students
            })

        # 8. Admin Users list (/api/admin/users)
        if path == "/api/admin/users":
            if not user or user["role"] != "admin":
                return self.send_json(403, {"error": "Chỉ dành cho Quản trị viên."})
            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT id, username, email, full_name, role, avatar, status, created_at FROM users ORDER BY created_at DESC")
            rows = cursor.fetchall()
            users_list = []
            for r in rows:
                users_list.append({
                    "id": r["id"],
                    "username": r["username"],
                    "email": r["email"],
                    "fullName": r["full_name"],
                    "role": r["role"],
                    "avatar": r["avatar"] or "",
                    "status": r["status"] or "active",
                    "createdAt": r["created_at"]
                })
            conn.close()
            return self.send_json(200, {"users": users_list})

        # 9. Admin Database Stats (/api/admin/database/stats)
        if path == "/api/admin/database/stats":
            if not user or user["role"] != "admin":
                return self.send_json(403, {"error": "Chỉ dành cho Quản trị viên."})
            import backend.database_manager as dbm
            stats = dbm.get_stats()
            integ = dbm.check_integrity()
            return self.send_json(200, {"stats": stats, "integrity": integ})

        # 9b. Admin Exercises list (/api/admin/exercises?lessonId=...)
        if path == "/api/admin/exercises":
            if not user or user["role"] != "admin":
                return self.send_json(403, {"error": "Chỉ dành cho Quản trị viên."})
            lesson_filter = query.get("lessonId", [""])[0].strip()
            conn = get_connection()
            cursor = conn.cursor()
            if lesson_filter:
                cursor.execute("""
                    SELECT e.*, l.title as lesson_title 
                    FROM exercises e 
                    JOIN lessons l ON e.lesson_id = l.id 
                    WHERE e.lesson_id = ? 
                    ORDER BY e.order_num ASC
                """, (lesson_filter,))
            else:
                cursor.execute("""
                    SELECT e.*, l.title as lesson_title 
                    FROM exercises e 
                    JOIN lessons l ON e.lesson_id = l.id 
                    ORDER BY l.order_num ASC, e.order_num ASC
                """)
            rows = cursor.fetchall()
            exercises_list = []
            for r in rows:
                exercises_list.append({
                    "id": r["id"],
                    "lessonId": r["lesson_id"],
                    "lessonTitle": r["lesson_title"],
                    "title": r["title"],
                    "level": r["level"],
                    "difficulty": r["difficulty"],
                    "points": r["points"],
                    "description": r["description"],
                    "starterCode": r["starter_code"],
                    "expectedOutput": r["expected_output"] or "",
                    "hint": r["hint"] or "",
                    "testKeywords": r["test_keywords"] or "[]",
                    "orderNum": r["order_num"]
                })
            conn.close()
            return self.send_json(200, {"exercises": exercises_list})

        # 9b2. Admin Get Exercise Test Cases (/api/admin/exercises/<id>/testcases)
        if path.startswith("/api/admin/exercises/") and path.endswith("/testcases"):
            if not user or user["role"] != "admin":
                return self.send_json(403, {"error": "Chỉ dành cho Quản trị viên."})
            parts = path.split("/")
            ex_id = parts[4]
            lesson_id = query.get("lessonId", [""])[0].strip()
            conn = get_connection()
            cursor = conn.cursor()
            if lesson_id:
                cursor.execute("""
                    SELECT id, lesson_id, exercise_id, input_data, expected_output, is_hidden, weight_points, order_num
                    FROM test_cases
                    WHERE exercise_id = ? AND lesson_id = ?
                    ORDER BY order_num ASC
                """, (ex_id, lesson_id))
            else:
                cursor.execute("""
                    SELECT id, lesson_id, exercise_id, input_data, expected_output, is_hidden, weight_points, order_num
                    FROM test_cases
                    WHERE exercise_id = ?
                    ORDER BY order_num ASC
                """, (ex_id,))
            testcases = [dict(r) for r in cursor.fetchall()]
            conn.close()
            return self.send_json(200, {"testcases": testcases, "total": len(testcases)})

        # 9c. Admin Submissions log (/api/admin/submissions?limit=50)
        if path == "/api/admin/submissions":
            if not user or user["role"] != "admin":
                return self.send_json(403, {"error": "Chỉ dành cho Quản trị viên."})
            limit_val = 50
            try:
                limit_val = min(100, max(10, int(query.get("limit", ["50"])[0])))
            except Exception:
                pass
            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("""
                SELECT s.id, s.user_id, s.lesson_id, s.exercise_id, s.code, s.output, s.passed, 
                       s.score, s.execution_time_ms, s.ai_feedback, s.teacher_score, s.teacher_feedback, s.graded_by, s.graded_at, s.submitted_at,
                       u.username, u.full_name, u.role as user_role, u.avatar,
                       l.title as lesson_title,
                       e.title as exercise_title
                FROM submissions s
                LEFT JOIN users u ON s.user_id = u.id
                LEFT JOIN lessons l ON s.lesson_id = l.id
                LEFT JOIN exercises e ON s.lesson_id = e.lesson_id AND s.exercise_id = e.id
                ORDER BY s.submitted_at DESC
                LIMIT ?
            """, (limit_val,))
            rows = cursor.fetchall()
            conn.close()
            subs_list = []
            for r in rows:
                subs_list.append({
                    "id": r["id"],
                    "userId": r["user_id"],
                    "username": r["username"] or "Khách",
                    "fullName": r["full_name"] or r["username"] or "Học viên",
                    "userRole": r["user_role"] or "student",
                    "avatar": r["avatar"] or "",
                    "lessonId": r["lesson_id"],
                    "lessonTitle": r["lesson_title"] or r["lesson_id"],
                    "exerciseId": r["exercise_id"],
                    "exerciseTitle": r["exercise_title"] or r["exercise_id"],
                    "code": r["code"],
                    "output": r["output"],
                    "passed": bool(r["passed"]),
                    "score": r["score"],
                    "executionTimeMs": r["execution_time_ms"],
                    "aiFeedback": r["ai_feedback"] or "",
                    "teacherScore": r["teacher_score"],
                    "teacherFeedback": r["teacher_feedback"] or "",
                    "gradedBy": r["graded_by"] or "",
                    "gradedAt": r["graded_at"] or "",
                    "finalScore": r["teacher_score"] if r["teacher_score"] is not None else r["score"],
                    "submittedAt": r["submitted_at"]
                })
            return self.send_json(200, {"submissions": subs_list})

        # 9d. Admin AI Chats log (/api/admin/ai-chats?limit=50)
        if path == "/api/admin/ai-chats":
            if not user or user["role"] != "admin":
                return self.send_json(403, {"error": "Chỉ dành cho Quản trị viên."})
            limit_val = 50
            try:
                limit_val = min(100, max(10, int(query.get("limit", ["50"])[0])))
            except Exception:
                pass
            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("""
                SELECT c.id, c.user_id, c.role, c.content, c.persona, c.code_snippet, c.lesson_id, c.created_at,
                       u.username, u.full_name, u.avatar,
                       l.title as lesson_title
                FROM ai_chat_messages c
                LEFT JOIN users u ON c.user_id = u.id
                LEFT JOIN lessons l ON c.lesson_id = l.id
                ORDER BY c.created_at DESC
                LIMIT ?
            """, (limit_val,))
            rows = cursor.fetchall()
            conn.close()
            chats_list = []
            for r in rows:
                chats_list.append({
                    "id": r["id"],
                    "userId": r["user_id"],
                    "username": r["username"] or "Ẩn danh",
                    "fullName": r["full_name"] or r["username"] or "Học viên",
                    "avatar": r["avatar"] or "",
                    "role": r["role"],
                    "content": r["content"],
                    "persona": r["persona"] or "tutor",
                    "codeSnippet": r["code_snippet"] or "",
                    "lessonId": r["lesson_id"] or "",
                    "lessonTitle": r["lesson_title"] or "",
                    "createdAt": r["created_at"]
                })
            return self.send_json(200, {"messages": chats_list})

        # 9f. Admin Comments moderation list (/api/admin/comments)
        if path == "/api/admin/comments":
            if not user or user["role"] != "admin":
                return self.send_json(403, {"error": "Chỉ dành cho Quản trị viên."})
            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("""
                SELECT c.id, c.lesson_id, c.user_id, c.parent_id, c.content, c.status, c.is_pinned, c.created_at,
                       u.username, u.full_name, u.avatar, u.role,
                       l.title as lesson_title
                FROM comments c
                LEFT JOIN users u ON c.user_id = u.id
                LEFT JOIN lessons l ON c.lesson_id = l.id
                ORDER BY c.is_pinned DESC, c.created_at DESC
                LIMIT 300
            """)
            comments = [dict(r) for r in cursor.fetchall()]
            conn.close()
            return self.send_json(200, {"comments": comments, "total": len(comments)})

        # 9g. Admin Announcements list (/api/admin/announcements)
        if path == "/api/admin/announcements":
            if not user or user["role"] != "admin":
                return self.send_json(403, {"error": "Chỉ dành cho Quản trị viên."})
            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT id, title, content, type, is_active, created_at FROM announcements ORDER BY created_at DESC")
            announcements = [dict(r) for r in cursor.fetchall()]
            conn.close()
            return self.send_json(200, {"announcements": announcements, "total": len(announcements)})

        # 9h. Admin Database Backups list (/api/admin/database/backups)
        if path == "/api/admin/database/backups":
            if not user or user["role"] != "admin":
                return self.send_json(403, {"error": "Chỉ dành cho Quản trị viên."})
            import backend.database_manager as dbm
            stats = dbm.get_stats()
            return self.send_json(200, {
                "backups": stats.get("backups", []),
                "count": stats.get("backups_count", 0),
                "size_kb": stats.get("size_kb", 0)
            })

        # 9i. Admin Audit Logs (/api/admin/audit-logs)
        if path == "/api/admin/audit-logs":
            if not user or user["role"] != "admin":
                return self.send_json(403, {"error": "Chỉ dành cho Quản trị viên."})
            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("""
                SELECT l.id, l.user_id, l.action, l.ip_address, l.details, l.created_at,
                       u.username, u.full_name, u.role
                FROM activity_logs l
                LEFT JOIN users u ON l.user_id = u.id
                ORDER BY l.created_at DESC
                LIMIT 150
            """)
            logs = [dict(r) for r in cursor.fetchall()]
            conn.close()
            return self.send_json(200, {"logs": logs, "total": len(logs)})

        # 9e. Admin AI Knowledge summary (/api/admin/ai-knowledge)
        if path == "/api/admin/ai-knowledge":
            if not user or user["role"] != "admin":
                return self.send_json(403, {"error": "Chỉ dành cho Quản trị viên."})
            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT COUNT(*) as cnt FROM vnoi_real_knowledge")
            vnoi_cnt = cursor.fetchone()["cnt"]
            cursor.execute("SELECT COUNT(*) as cnt FROM lessons")
            lesson_cnt = cursor.fetchone()["cnt"]
            cursor.execute("SELECT COUNT(*) as cnt FROM exercises")
            ex_cnt = cursor.fetchone()["cnt"]
            cursor.execute("SELECT COUNT(*) as cnt FROM submissions")
            sub_cnt = cursor.fetchone()["cnt"]
            cursor.execute("SELECT COUNT(*) as cnt FROM ai_chat_messages")
            chat_cnt = cursor.fetchone()["cnt"]

            cursor.execute("SELECT id, title, category, author, source_url, updated_at FROM vnoi_real_knowledge ORDER BY title ASC")
            articles = [dict(r) for r in cursor.fetchall()]
            conn.close()

            return self.send_json(200, {
                "vnoiCount": vnoi_cnt,
                "lessonCount": lesson_cnt,
                "exerciseCount": ex_cnt,
                "submissionsLearned": sub_cnt,
                "chatsRecorded": chat_cnt,
                "articles": articles
            })

        # 10. Verify Certificate (/api/certificates/verify?code=...)
        if path == "/api/certificates/verify":
            code = query.get("code", [""])[0].strip()
            if not code:
                return self.send_json(400, {"error": "Thiếu mã chứng chỉ cần tra cứu."})
            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("""
                SELECT c.cert_code, c.course_name, c.final_score, c.issued_at, c.verification_hash,
                       u.full_name, u.username, u.avatar
                FROM certificates c
                JOIN users u ON c.user_id = u.id
                WHERE c.cert_code = ?
            """, (code,))
            row = cursor.fetchone()
            conn.close()
            if not row:
                return self.send_json(404, {"valid": False, "error": f"Không tìm thấy chứng chỉ với mã {code}."})
            return self.send_json(200, {
                "valid": True,
                "certCode": row["cert_code"],
                "courseName": row["course_name"],
                "studentName": row["full_name"] or row["username"],
                "username": row["username"],
                "finalScore": row["final_score"],
                "issuedAt": row["issued_at"],
                "verificationHash": row["verification_hash"]
            })

        # 11. My Certificates (/api/certificates/me)
        if path == "/api/certificates/me":
            if not user:
                return self.send_json(401, {"error": "Cần đăng nhập."})
            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM certificates WHERE user_id = ? ORDER BY issued_at DESC", (user["id"],))
            certs = [dict(r) for r in cursor.fetchall()]
            conn.close()
            return self.send_json(200, {"certificates": certs})

        # 12. Achievements with unlock status (/api/achievements)
        if path == "/api/achievements":
            conn = get_connection()
            cursor = conn.cursor()
            if user:
                cursor.execute("""
                    SELECT a.id, a.code, a.title, a.description, a.points, a.order_num,
                           ua.unlocked_at, CASE WHEN ua.unlocked_at IS NOT NULL THEN 1 ELSE 0 END as unlocked
                    FROM achievements a
                    LEFT JOIN user_achievements ua ON a.id = ua.achievement_id AND ua.user_id = ?
                    ORDER BY a.order_num ASC
                """, (user["id"],))
            else:
                cursor.execute("SELECT id, code, title, description, points, order_num, 0 as unlocked, NULL as unlocked_at FROM achievements ORDER BY order_num ASC")
            ach_rows = [dict(r) for r in cursor.fetchall()]
            conn.close()
            return self.send_json(200, {"achievements": ach_rows})

        return self.send_json(404, {"error": "Endpoint không tồn tại."})

    # ---------------------------------------------------------
    # Routing: POST
    # ---------------------------------------------------------
    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        body = self.read_json_body()
        user = self.get_auth_user()

        if body is None:
            return self.send_json(413, {"error": "Dung lượng dữ liệu gửi lên vượt quá giới hạn cho phép (10MB)."})

        client_ip = self.client_address[0] if self.client_address else "127.0.0.1"

        # Rate limiting cho biên dịch code và nộp bài (30 req / phút / IP)
        if path in ("/api/compile", "/api/submit-exercise"):
            allowed, retry_sec = rate_limiter.is_allowed(f"compile:{client_ip}", max_requests=30, window_seconds=60)
            if not allowed:
                return self.send_json(429, {
                    "error": f"Bạn đang gửi yêu cầu biên dịch quá nhanh. Vui lòng thử lại sau {retry_sec} giây.",
                    "retryAfter": retry_sec
                })

        # Rate limiting cho đăng nhập chống tấn công dò mật khẩu (10 req / phút / IP)
        if path == "/api/auth/login":
            allowed, retry_sec = rate_limiter.is_allowed(f"login:{client_ip}", max_requests=10, window_seconds=60)
            if not allowed:
                return self.send_json(429, {
                    "error": f"Quá nhiều lần thử đăng nhập. Vui lòng chờ {retry_sec} giây trước khi thử lại.",
                    "retryAfter": retry_sec
                })

        # 1. Register (/api/auth/register)
        if path == "/api/auth/register":
            username = body.get("username", "")
            email = body.get("email", "")
            password = body.get("password", "")
            full_name = body.get("fullName", "")
            ok, msg_or_token, user_data = register_user(username, email, password, full_name)
            if not ok:
                return self.send_json(400, {"error": msg_or_token})
            return self.send_json(201, {
                "token": msg_or_token,
                "user": user_data,
                "message": "Đăng ký tài khoản thành công!"
            })

        # 2. Login (/api/auth/login)
        if path == "/api/auth/login":
            identity = body.get("username") or body.get("email") or ""
            password = body.get("password", "")
            ok, msg_or_token, user_data = authenticate_user(identity, password)
            if not ok:
                return self.send_json(400, {"error": msg_or_token})
            return self.send_json(200, {
                "token": msg_or_token,
                "user": user_data,
                "message": "Đăng nhập thành công!"
            })

        # 3. Logout (/api/auth/logout)
        if path == "/api/auth/logout":
            token = self.headers.get("Authorization", "").replace("Bearer ", "").strip()
            delete_session(token)
            return self.send_json(200, {"message": "Đã đăng xuất."})

        # 4. Real C++ Compiler Sandbox (/api/compile)
        if path == "/api/compile":
            code = body.get("code", "")
            stdin_val = body.get("input", "")
            timeout = min(10, max(2, int(body.get("timeout", 5))))

            result = compile_and_run(code, stdin_input=stdin_val, timeout_sec=timeout)
            return self.send_json(200, result)

        # 5. Automated AI Exercise Submission (/api/submit-exercise)
        if path == "/api/submit-exercise":
            user = self.get_auth_user()
            user_id = user["id"] if user else None

            code = body.get("code", "")
            lesson_id = body.get("lessonId", "")
            exercise_id = body.get("exerciseId", "")
            stdin_val = body.get("input", "")

            conn = get_connection()
            cursor = conn.cursor()

            expected_output = body.get("expectedOutput", "")
            test_keywords = body.get("testKeywords", [])

            # Check test cases from database
            cursor.execute("""
                SELECT id, input_data, expected_output, is_hidden, weight_points, order_num
                FROM test_cases
                WHERE lesson_id = ? AND exercise_id = ?
                ORDER BY order_num ASC
            """, (lesson_id, exercise_id))
            db_test_cases = [dict(r) for r in cursor.fetchall()]

            # If not provided, fetch from database exercises
            exercise_title = ""
            exercise_description = ""
            if lesson_id and exercise_id:
                cursor.execute("SELECT title, description, expected_output, test_keywords FROM exercises WHERE lesson_id = ? AND id = ?", (lesson_id, exercise_id))
                ex_row = cursor.fetchone()
                if ex_row:
                    exercise_title = ex_row["title"] or ""
                    exercise_description = ex_row["description"] or ""
                    if not expected_output:
                        expected_output = ex_row["expected_output"]
                        test_keywords = json.loads(ex_row["test_keywords"] or "[]")

            # Lấy tiêu đề, chương và nội dung bài học để AI định hướng ôn tập chính xác từng phần
            lesson_title = ""
            lesson_chapter = ""
            lesson_content = ""
            if lesson_id:
                try:
                    cursor.execute("SELECT title, chapter, content FROM lessons WHERE id = ?", (lesson_id,))
                    l_row = cursor.fetchone()
                    if l_row:
                        lesson_title = l_row["title"] or ""
                        lesson_chapter = l_row["chapter"] or ""
                        lesson_content = l_row["content"] or ""
                except Exception:
                    pass

            eval_res = evaluate_exercise(
                code, 
                expected_output, 
                test_keywords, 
                stdin_input=stdin_val, 
                test_cases=db_test_cases,
                lesson_title=lesson_title,
                lesson_id=lesson_id,
                lesson_chapter=lesson_chapter,
                lesson_content=lesson_content,
                exercise_title=exercise_title,
                exercise_description=exercise_description
            )

            # Record submission in database
            now = datetime.now().isoformat()
            sub_id = "sub-" + str(uuid.uuid4())[:8]
            if user_id:
                try:
                    cursor.execute("""
                        INSERT INTO submissions (id, user_id, lesson_id, exercise_id, code, output, passed, score, execution_time_ms, ai_feedback, submitted_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        sub_id,
                        user_id,
                        lesson_id,
                        exercise_id,
                        code,
                        eval_res.get("output", ""),
                        1 if eval_res.get("passed") else 0,
                        eval_res.get("score", 0),
                        eval_res.get("execution", {}).get("execution_time_ms", 0),
                        json.dumps(eval_res.get("strengths", []) + eval_res.get("improvements", []), ensure_ascii=False),
                        now
                    ))
                except Exception as ex:
                    print(f"[Submission log] Không thể ghi bản ghi submission: {ex}")

            # Streak tracking & Progress updating
            new_achievements = []
            if user_id:
                # 1. Update streak
                today_str = datetime.now().strftime("%Y-%m-%d")
                cursor.execute("SELECT current_streak, longest_streak, last_study_date FROM users WHERE id = ?", (user_id,))
                u_row = cursor.fetchone()
                if u_row:
                    curr_s = u_row["current_streak"] or 0
                    long_s = u_row["longest_streak"] or 0
                    last_d = u_row["last_study_date"]
                    if last_d != today_str:
                        yesterday_str = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
                        if last_d == yesterday_str:
                            curr_s += 1
                        else:
                            curr_s = 1
                        long_s = max(long_s, curr_s)
                        cursor.execute("UPDATE users SET current_streak = ?, longest_streak = ?, last_study_date = ? WHERE id = ?", (curr_s, long_s, today_str, user_id))

                # 2. Update progress
                if lesson_id:
                    cursor.execute("SELECT id, status, score FROM progress WHERE user_id = ? AND lesson_id = ?", (user_id, lesson_id))
                    prog_row = cursor.fetchone()
                    new_status = "completed" if eval_res["passed"] else "in_progress"
                    new_score = max(eval_res["score"], prog_row["score"] if prog_row else 0)

                    if prog_row:
                        cursor.execute("""
                            UPDATE progress
                            SET status = ?, code = ?, score = ?, comprehension_level = ?, updated_at = ?, completed_at = CASE WHEN ? = 'completed' AND completed_at IS NULL THEN ? ELSE completed_at END
                            WHERE user_id = ? AND lesson_id = ?
                        """, (new_status, code, new_score, eval_res["comprehensionLevel"], now, new_status, now, user_id, lesson_id))
                    else:
                        cursor.execute("""
                            INSERT INTO progress (id, user_id, lesson_id, status, code, score, comprehension_level, completed_at, updated_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """, ("prog-" + str(uuid.uuid4())[:8], user_id, lesson_id, new_status, code, new_score, eval_res["comprehensionLevel"], now if new_status == "completed" else None, now))

                # 3. Check and unlock achievements
                if eval_res.get("passed"):
                    cursor.execute("SELECT COUNT(DISTINCT lesson_id) as cnt FROM progress WHERE user_id = ? AND status = 'completed'", (user_id,))
                    comp_cnt = cursor.fetchone()["cnt"] or 0

                    cursor.execute("SELECT achievement_id FROM user_achievements WHERE user_id = ?", (user_id,))
                    unlocked_ids = {r["achievement_id"] for r in cursor.fetchall()}

                    candidates = []
                    if comp_cnt >= 1:
                        candidates.append("first_lesson")
                    if comp_cnt >= 3:
                        candidates.append("three_lessons")
                    if comp_cnt >= 5:
                        candidates.append("five_lessons")
                    if comp_cnt >= 10:
                        candidates.append("half_way")
                    if comp_cnt >= 20:
                        candidates.append("master")
                    if eval_res.get("score", 0) >= 100:
                        candidates.append("high_score")

                    for code_name in candidates:
                        cursor.execute("SELECT id, title, description, points FROM achievements WHERE code = ?", (code_name,))
                        ach = cursor.fetchone()
                        if ach and ach["id"] not in unlocked_ids:
                            cursor.execute("INSERT INTO user_achievements (user_id, achievement_id, unlocked_at) VALUES (?, ?, ?)", (user_id, ach["id"], now))
                            new_achievements.append(dict(ach))

                # 4. Activity log
                cursor.execute("""
                    INSERT INTO activity_logs (id, user_id, action, ip_address, details, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                """, (
                    str(uuid.uuid4()),
                    user_id,
                    "submit_exercise",
                    client_ip,
                    f"Lesson: {lesson_id}, Ex: {exercise_id}, Score: {eval_res.get('score', 0)}, Passed: {eval_res.get('passed')}",
                    now
                ))

            conn.commit()
            conn.close()

            eval_res["newAchievements"] = new_achievements
            return self.send_json(200, eval_res)

        # 6. Save User Progress Draft (/api/progress)
        if path == "/api/progress":
            user = self.get_auth_user()
            if not user:
                return self.send_json(401, {"error": "Cần đăng nhập."})

            lesson_id = body.get("lessonId", "")
            code = body.get("code", "")
            status = body.get("status", "in_progress")
            score = int(body.get("score", 0))

            if not lesson_id:
                return self.send_json(400, {"error": "Thiếu lessonId."})

            now = datetime.now().isoformat()
            conn = get_connection()
            cursor = conn.cursor()

            cursor.execute("SELECT id, status, score FROM progress WHERE user_id = ? AND lesson_id = ?", (user["id"], lesson_id))
            prog = cursor.fetchone()
            if prog:
                cursor.execute("""
                    UPDATE progress
                    SET status = ?, code = ?, score = MAX(score, ?), updated_at = ?, completed_at = CASE WHEN ? = 'completed' AND completed_at IS NULL THEN ? ELSE completed_at END
                    WHERE user_id = ? AND lesson_id = ?
                """, (status, code, score, now, status, now, user["id"], lesson_id))
            else:
                cursor.execute("""
                    INSERT INTO progress (id, user_id, lesson_id, status, code, score, comprehension_level, completed_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, '', ?, ?)
                """, ("prog-" + str(datetime.now().timestamp()), user["id"], lesson_id, status, code, score, now if status == "completed" else None, now))

            conn.commit()
            conn.close()
            return self.send_json(200, {"message": "Đã lưu tiến độ thành công."})

        # 7. Reset User Progress (/api/progress/reset)
        if path == "/api/progress/reset":
            user = self.get_auth_user()
            if not user:
                return self.send_json(401, {"error": "Cần đăng nhập."})

            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("DELETE FROM progress WHERE user_id = ?", (user["id"],))
            conn.commit()
            conn.close()
            return self.send_json(200, {"message": "Đã đặt lại toàn bộ tiến độ học tập."})

        # 8. AI Mentor Ask (/api/ai/ask)
        if path == "/api/ai/ask":
            from backend.compiler import get_ai_mentor_reply
            message = body.get("message", "")
            code = body.get("code", "")
            lesson_id = body.get("lessonId", "")
            history = body.get("history", [])
            persona = body.get("persona", "tutor")

            # 1. User Context (Tên, tiến độ, điểm số, streak)
            user_context = None
            if user:
                try:
                    conn = get_connection()
                    cursor = conn.cursor()
                    cursor.execute("""
                        SELECT 
                            u.full_name, u.username, u.current_streak,
                            COUNT(CASE WHEN p.status = 'completed' THEN 1 END) as completed_lessons,
                            COALESCE(AVG(p.score), 0) as avg_score
                        FROM users u
                        LEFT JOIN progress p ON u.id = p.user_id
                        WHERE u.id = ?
                        GROUP BY u.id
                    """, (user["id"],))
                    u_row = cursor.fetchone()
                    if u_row:
                        user_context = dict(u_row)
                    conn.close()
                except Exception as ex:
                    print(f"[AI Ask] Lỗi lấy context người dùng: {ex}")

            # 2. Detailed Lesson Context (Nội dung lý thuyết, bài tập)
            lesson_info = None
            if lesson_id:
                try:
                    conn = get_connection()
                    cursor = conn.cursor()
                    cursor.execute("SELECT id, title, chapter, description, content, starter_code FROM lessons WHERE id = ?", (lesson_id,))
                    row = cursor.fetchone()
                    if row:
                        lesson_info = dict(row)
                        cursor.execute("SELECT id, title, description, expected_output, test_keywords FROM exercises WHERE lesson_id = ?", (lesson_id,))
                        lesson_info["exercises"] = [dict(ex) for ex in cursor.fetchall()]
                    conn.close()
                except Exception as ex:
                    print(f"[AI Ask] Lỗi truy vấn bài học: {ex}")

            try:
                ai_resp = get_ai_mentor_reply(
                    message, 
                    code=code, 
                    lesson_info=lesson_info, 
                    history=history,
                    persona=persona,
                    user_context=user_context
                )
            except Exception as ex:
                print(f"[AI Ask] Lỗi get_ai_mentor_reply: {ex}")
                ai_resp = {
                    "reply": "Xin lỗi, đã có gián đoạn xử lý tạm thời. Bạn hãy thử lại câu hỏi nhé!",
                    "provider": "builtin"
                }

            # 3. Lưu tin nhắn vào Database (Persistent Chat History)
            if user and user.get("id"):
                now_str = datetime.now().isoformat()
                try:
                    conn = get_connection()
                    cursor = conn.cursor()
                    # Tin nhắn người dùng
                    cursor.execute("""
                        INSERT INTO ai_chat_messages (id, user_id, role, content, persona, code_snippet, lesson_id, created_at)
                        VALUES (?, ?, 'user', ?, ?, ?, ?, ?)
                    """, (
                        str(uuid.uuid4()), user["id"], message, persona, code or '', lesson_id or '', now_str
                    ))
                    # Phản hồi của AI
                    cursor.execute("""
                        INSERT INTO ai_chat_messages (id, user_id, role, content, persona, code_snippet, lesson_id, created_at)
                        VALUES (?, ?, 'assistant', ?, ?, '', ?, ?)
                    """, (
                        str(uuid.uuid4()), user["id"], ai_resp.get("reply", ""), persona, lesson_id or '', datetime.now().isoformat()
                    ))
                    conn.commit()
                    conn.close()
                except Exception as ex:
                    print(f"[AI Chat log] Lỗi lưu tin nhắn chat: {ex}")

            return self.send_json(200, ai_resp)

        # 8b. Configure AI Key (/api/ai/config)
        if path == "/api/ai/config":
            gemini_key = body.get("geminiKey", "").strip()
            openai_key = body.get("openaiKey", "").strip()
            groq_key = body.get("groqKey", "").strip()
            cfg_path = os.path.join(os.path.dirname(__file__), "config.json")
            cfg = {}
            if os.path.exists(cfg_path):
                try:
                    with open(cfg_path, "r", encoding="utf-8") as f:
                        cfg = json.load(f)
                except Exception:
                    pass
            if gemini_key:
                cfg["GEMINI_API_KEY"] = gemini_key
            if openai_key:
                cfg["OPENAI_API_KEY"] = openai_key
            if groq_key:
                cfg["GROQ_API_KEY"] = groq_key
            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump(cfg, f, indent=2)
            return self.send_json(200, {"message": "Đã lưu cấu hình AI thành công."})

        # 8. Admin Create Lesson (/api/lessons)
        if path == "/api/lessons":
            user = self.get_auth_user()
            if not user or user["role"] != "admin":
                return self.send_json(403, {"error": "Chỉ Quản trị viên mới có quyền tạo bài học."})

            title = body.get("title", "").strip()
            chapter = body.get("chapter", "").strip()
            if not title:
                return self.send_json(400, {"error": "Tiêu đề bài học không được để trống."})

            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT MAX(order_num) as max_order FROM lessons")
            max_order = cursor.fetchone()["max_order"] or 0
            order_num = max_order + 1
            lid = body.get("id", "").strip() or f"lesson-{order_num:02d}"
            cursor.execute("SELECT id FROM lessons WHERE id = ?", (lid,))
            if cursor.fetchone():
                lid = f"lesson-{order_num:02d}-{int(time.time())}"
            now = datetime.now().isoformat()

            cursor.execute("""
                INSERT INTO lessons (id, title, chapter, description, level, duration, content, example, exercise_title, exercise_description, starter_code, order_num, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                lid,
                title,
                chapter or "Chương mới",
                body.get("description", ""),
                body.get("level", "Cơ bản"),
                body.get("duration", "20 phút"),
                body.get("content", ""),
                body.get("example", ""),
                body.get("exerciseTitle", "Bài tập thực hành"),
                body.get("exerciseDescription", ""),
                body.get("starterCode", "#include <iostream>\nusing namespace std;\n\nint main() {\n    return 0;\n}"),
                order_num,
                now
            ))
            conn.commit()
            conn.close()
            return self.send_json(201, {"message": "Tạo bài học thành công!", "id": lid})

        # 9. Admin Database Backup (/api/admin/database/backup)
        if path == "/api/admin/database/backup":
            if not user or user["role"] != "admin":
                return self.send_json(403, {"error": "Chỉ dành cho Quản trị viên."})
            import backend.database_manager as dbm
            result = dbm.backup_database()
            # Log audit
            now = datetime.now().isoformat()
            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO activity_logs (id, user_id, action, ip_address, details, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (str(uuid.uuid4()), user["id"], "backup_database", client_ip, f"Created backup: {result.get('filename')}", now))
            conn.commit()
            conn.close()
            return self.send_json(200, result)

        # 9b. Admin Database Restore (/api/admin/database/restore)
        if path == "/api/admin/database/restore":
            if not user or user["role"] != "admin":
                return self.send_json(403, {"error": "Chỉ dành cho Quản trị viên."})
            filename = body.get("filename", "").strip()
            if not filename:
                return self.send_json(400, {"error": "Vui lòng chỉ định tệp bản sao lưu cần phục hồi."})
            clean_filename = os.path.basename(filename)
            import backend.database_manager as dbm
            try:
                dbm.restore_database(clean_filename)
                now = datetime.now().isoformat()
                conn = get_connection()
                cursor = conn.cursor()
                cursor.execute("""
                    INSERT INTO activity_logs (id, user_id, action, ip_address, details, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                """, (str(uuid.uuid4()), user["id"], "restore_database", client_ip, f"Restored DB from: {clean_filename}", now))
                conn.commit()
                conn.close()
                return self.send_json(200, {"message": f"Phục hồi cơ sở dữ liệu thành công từ bản sao lưu {clean_filename}!"})
            except Exception as e:
                return self.send_json(500, {"error": f"Lỗi phục hồi: {str(e)}"})

        # 10. Admin Database Export (/api/admin/database/export)
        if path == "/api/admin/database/export":
            if not user or user["role"] != "admin":
                return self.send_json(403, {"error": "Chỉ dành cho Quản trị viên."})
            import backend.database_manager as dbm
            sql_p = dbm.export_sql()
            json_p = dbm.export_json()
            return self.send_json(200, {
                "message": "Xuất dữ liệu Database thành công!",
                "sql": os.path.basename(sql_p),
                "json": os.path.basename(json_p)
            })

        # 10b. Admin Sync Real Data from VNOI Wiki (/api/admin/sync-real-data)
        if path == "/api/admin/sync-real-data":
            if not user or user["role"] != "admin":
                return self.send_json(403, {"error": "Chỉ dành cho Quản trị viên."})
            try:
                from backend.real_data_sync import sync_real_data
                count = sync_real_data()
                return self.send_json(200, {
                    "success": True,
                    "count": count,
                    "message": f"Đã đồng bộ thành công {count} tài liệu C++ & Thuật toán chính thức từ VNOI Wiki."
                })
            except Exception as e:
                return self.send_json(500, {"error": f"Lỗi đồng bộ dữ liệu VNOI: {str(e)}"})

        # 10b2. Admin Create Announcement (/api/admin/announcements)
        if path == "/api/admin/announcements":
            if not user or user["role"] != "admin":
                return self.send_json(403, {"error": "Chỉ Quản trị viên mới có quyền đăng thông báo hệ thống."})
            title = body.get("title", "").strip()
            content = body.get("content", "").strip()
            ann_type = body.get("type", "info").strip()
            if not title or not content:
                return self.send_json(400, {"error": "Tiêu đề và nội dung thông báo không được để trống."})
            aid = "ann-" + str(uuid.uuid4())[:8]
            now = datetime.now().isoformat()
            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO announcements (id, title, content, type, is_active, created_at)
                VALUES (?, ?, ?, ?, 1, ?)
            """, (aid, title, content, ann_type, now))
            cursor.execute("""
                INSERT INTO activity_logs (id, user_id, action, ip_address, details, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (str(uuid.uuid4()), user["id"], "create_announcement", client_ip, f"Announcement: {aid} - {title}", now))
            conn.commit()
            conn.close()
            return self.send_json(201, {"message": "Đã phát thông báo thành công!", "announcementId": aid})

        # 10c2. Admin Create Exercise Test Case (/api/admin/exercises/<id>/testcases)
        if path.startswith("/api/admin/exercises/") and path.endswith("/testcases"):
            if not user or user["role"] != "admin":
                return self.send_json(403, {"error": "Chỉ Quản trị viên mới có quyền thêm test case."})
            parts = path.split("/")
            ex_id = parts[4]
            lesson_id = body.get("lessonId", "").strip()
            input_data = body.get("inputData", "")
            expected_output = body.get("expectedOutput", "").strip()
            is_hidden = 1 if body.get("isHidden") else 0
            weight_points = int(body.get("weightPoints", 50))
            order_num = int(body.get("orderNum", 1))

            if not lesson_id:
                return self.send_json(400, {"error": "Thiếu mã chuyên đề bài học (lessonId)."})

            tcid = f"tc-{lesson_id}-{ex_id}-{int(datetime.now().timestamp() * 1000) % 100000}"
            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO test_cases (id, lesson_id, exercise_id, input_data, expected_output, is_hidden, weight_points, order_num)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (tcid, lesson_id, ex_id, input_data, expected_output, is_hidden, weight_points, order_num))
            conn.commit()
            conn.close()
            return self.send_json(201, {"message": "Đã thêm Test Case thành công!", "testCaseId": tcid})

        # 10c. Admin Create Exercise (/api/admin/exercises)
        if path == "/api/admin/exercises":
            if not user or user["role"] != "admin":
                return self.send_json(403, {"error": "Chỉ Quản trị viên mới có quyền tạo bài tập."})

            lesson_id = body.get("lessonId", "").strip()
            title = body.get("title", "").strip()
            if not lesson_id or not title:
                return self.send_json(400, {"error": "Mã bài học (lessonId) và Tiêu đề bài tập không được để trống."})

            conn = get_connection()
            cursor = conn.cursor()
            
            # Check lesson exists
            cursor.execute("SELECT id FROM lessons WHERE id = ?", (lesson_id,))
            if not cursor.fetchone():
                conn.close()
                return self.send_json(404, {"error": f"Không tìm thấy bài học '{lesson_id}'."})

            # Calculate order_num and exercise ID
            cursor.execute("SELECT MAX(order_num) as max_order FROM exercises WHERE lesson_id = ?", (lesson_id,))
            max_order = cursor.fetchone()["max_order"] or 0
            order_num = body.get("orderNum", max_order + 1)
            ex_id = body.get("id", "").strip() or f"ex-{order_num:02d}"

            # Check if (lesson_id, id) already exists
            cursor.execute("SELECT id FROM exercises WHERE lesson_id = ? AND id = ?", (lesson_id, ex_id))
            if cursor.fetchone():
                ex_id = f"ex-{order_num:02d}-{int(time.time())}"

            level = body.get("level", "Cơ bản")
            difficulty = body.get("difficulty", "easy")
            try:
                points = int(body.get("points", 100))
            except Exception:
                points = 100
            description = body.get("description", "").strip()
            starter_code = body.get("starterCode", "#include <iostream>\nusing namespace std;\n\nint main() {\n    // Viết code tại đây\n    return 0;\n}")
            expected_output = body.get("expectedOutput", "")
            hint = body.get("hint", "")
            test_keywords = body.get("testKeywords", "[]")
            if isinstance(test_keywords, list):
                test_keywords = json.dumps(test_keywords, ensure_ascii=False)

            cursor.execute("""
                INSERT INTO exercises (id, lesson_id, title, level, difficulty, points, description, starter_code, expected_output, hint, test_keywords, order_num)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (ex_id, lesson_id, title, level, difficulty, points, description, starter_code, expected_output, hint, test_keywords, order_num))
            conn.commit()
            conn.close()
            return self.send_json(201, {
                "message": "Tạo bài tập mới thành công!",
                "exercise": {
                    "id": ex_id,
                    "lessonId": lesson_id,
                    "title": title,
                    "level": level,
                    "difficulty": difficulty,
                    "points": points
                }
            })

        # 10e. Admin Reset User Password (/api/admin/users/<id>/reset-password)
        if path.startswith("/api/admin/users/") and path.endswith("/reset-password"):
            if not user or user["role"] != "admin":
                return self.send_json(403, {"error": "Chỉ Quản trị viên mới có quyền cấp lại mật khẩu."})

            parts = path.split("/")
            target_uid = parts[4].strip() if len(parts) >= 6 else ""
            new_pass = body.get("newPassword", "").strip() or "Cpp@123456"

            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT id, username FROM users WHERE id = ?", (target_uid,))
            target_user = cursor.fetchone()
            if not target_user:
                conn.close()
                return self.send_json(404, {"error": "Không tìm thấy người dùng."})

            hashed = hash_password(new_pass)
            now = datetime.now().isoformat()
            cursor.execute("UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?", (hashed, now, target_uid))
            conn.commit()
            conn.close()
            return self.send_json(200, {
                "message": f"Đã cấp lại mật khẩu cho tài khoản '{target_user['username']}' thành công.",
                "userId": target_uid,
                "newPassword": new_pass
            })

        # 10e2. Admin Create Single User (/api/admin/users)
        if path == "/api/admin/users":
            if not user or user["role"] != "admin":
                return self.send_json(403, {"error": "Chỉ Quản trị viên mới có quyền tạo tài khoản mới."})

            username = str(body.get("username", "")).strip().lower()
            full_name = str(body.get("fullName", "")).strip() or username
            email = str(body.get("email", "")).strip().lower()
            raw_pass = str(body.get("password", "")).strip()
            role = str(body.get("role", "student")).strip().lower()
            status = str(body.get("status", "active")).strip().lower()

            if not username or len(username) < 3:
                return self.send_json(400, {"error": "Tên đăng nhập phải có ít nhất 3 ký tự."})
            if not raw_pass or len(raw_pass) < 6:
                return self.send_json(400, {"error": "Mật khẩu phải có ít nhất 6 ký tự."})
            if role not in ["student", "moderator", "admin"]:
                return self.send_json(400, {"error": "Vai trò không hợp lệ."})
            if status not in ["active", "suspended"]:
                status = "active"
            if not email:
                email = f"{username}@student.codelearn.io"

            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT id FROM users WHERE username = ? OR email = ?", (username, email))
            if cursor.fetchone():
                conn.close()
                return self.send_json(409, {"error": "Tên đăng nhập hoặc email đã tồn tại trong hệ thống."})

            uid = f"user-{uuid.uuid4().hex[:8]}"
            hashed = hash_password(raw_pass)
            now = datetime.now().isoformat()
            cursor.execute("""
                INSERT INTO users (id, username, email, password_hash, full_name, role, avatar, status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, '', ?, ?, ?)
            """, (uid, username, email, hashed, full_name, role, status, now, now))
            conn.commit()
            conn.close()

            log_activity(user["id"], "admin_create_user", f"Tạo tài khoản mới: {username} ({role})")
            return self.send_json(201, {
                "message": f"Đã tạo tài khoản '{username}' thành công!",
                "user": {
                    "id": uid,
                    "username": username,
                    "fullName": full_name,
                    "email": email,
                    "role": role,
                    "status": status,
                    "createdAt": now
                }
            })

        # 10f. Admin Batch Import Users (/api/admin/users/batch-import)
        if path == "/api/admin/users/batch-import":
            if not user or user["role"] != "admin":
                return self.send_json(403, {"error": "Chỉ Quản trị viên mới có quyền nhập danh sách học viên."})

            students = body.get("students", [])
            if not students or not isinstance(students, list):
                return self.send_json(400, {"error": "Danh sách học viên trống hoặc không đúng định dạng."})

            conn = get_connection()
            cursor = conn.cursor()
            imported_count = 0
            skipped_count = 0
            now = datetime.now().isoformat()

            for st in students:
                username = str(st.get("username", "")).strip().lower()
                full_name = str(st.get("fullName", "")).strip() or username
                email = str(st.get("email", "")).strip().lower()
                raw_pass = str(st.get("password", "")).strip() or "Cpp@123456"

                if not username:
                    skipped_count += 1
                    continue

                if not email:
                    email = f"{username}@student.codelearn.io"

                cursor.execute("SELECT id FROM users WHERE username = ? OR email = ?", (username, email))
                if cursor.fetchone():
                    skipped_count += 1
                    continue

                uid = f"user-{uuid.uuid4().hex[:8]}"
                hashed = hash_password(raw_pass)
                cursor.execute("""
                    INSERT INTO users (id, username, email, password_hash, full_name, role, avatar, status, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, 'student', '', 'active', ?, ?)
                """, (uid, username, email, hashed, full_name, now, now))
                imported_count += 1

            conn.commit()
            conn.close()
            return self.send_json(200, {
                "message": f"Đã nhập thành công {imported_count} học viên mới (bỏ qua {skipped_count} bản ghi trùng).",
                "imported": imported_count,
                "skipped": skipped_count
            })

        # 10d. Admin Sync AI Knowledge (/api/admin/ai-knowledge/sync)
        if path == "/api/admin/ai-knowledge/sync":
            if not user or user["role"] != "admin":
                return self.send_json(403, {"error": "Chỉ Quản trị viên mới có quyền đồng bộ tri thức AI."})
            try:
                from backend.real_data_sync import sync_real_data
                count = sync_real_data()
                return self.send_json(200, {
                    "success": True,
                    "count": count,
                    "message": f"Đã đồng bộ thành công tri thức AI: {count} chuyên đề học thuật VNOI Wiki và toàn bộ bài giảng C++."
                })
            except Exception as e:
                return self.send_json(500, {"error": f"Lỗi đồng bộ tri thức AI: {str(e)}"})

        # 11. Claim Certificate (/api/certificates/claim)
        if path == "/api/certificates/claim":
            if not user:
                return self.send_json(401, {"error": "Bạn cần đăng nhập để cấp chứng chỉ."})

            conn = get_connection()
            cursor = conn.cursor()

            # Check existing certificate
            cursor.execute("""
                SELECT c.cert_code, c.course_name, c.final_score, c.issued_at, c.verification_hash,
                       u.full_name, u.username
                FROM certificates c
                JOIN users u ON c.user_id = u.id
                WHERE c.user_id = ?
            """, (user["id"],))
            existing = cursor.fetchone()
            if existing:
                conn.close()
                return self.send_json(200, {
                    "claimed": True,
                    "isNew": False,
                    "certCode": existing["cert_code"],
                    "courseName": existing["course_name"],
                    "studentName": existing["full_name"] or existing["username"],
                    "finalScore": existing["final_score"],
                    "issuedAt": existing["issued_at"],
                    "verificationHash": existing["verification_hash"]
                })

            # Calculate user's average score across completed lessons
            cursor.execute("""
                SELECT COUNT(DISTINCT lesson_id) as comp_cnt, AVG(score) as avg_score
                FROM progress
                WHERE user_id = ? AND status = 'completed'
            """, (user["id"],))
            stats = cursor.fetchone()
            comp_cnt = stats["comp_cnt"] or 0
            avg_score = round(stats["avg_score"] or 90) if stats["avg_score"] is not None else 90

            # Check total lessons in curriculum
            cursor.execute("SELECT COUNT(*) as total_lessons FROM lessons")
            total_row = cursor.fetchone()
            total_lessons = total_row["total_lessons"] if total_row and total_row["total_lessons"] > 0 else 20

            # Require completing all lessons (unless admin preview)
            if comp_cnt < total_lessons and user.get("role") != "admin":
                conn.close()
                return self.send_json(403, {
                    "error": f"Bạn cần hoàn thành tất cả {total_lessons} bài học để được cấp Giấy Chứng Nhận Tốt Nghiệp C++ Master. (Hiện tại: {comp_cnt}/{total_lessons} bài)",
                    "completed": comp_cnt,
                    "total": total_lessons,
                    "unlocked": False
                })

            # Generate unique cert code and sha256 hash
            cert_uuid = str(uuid.uuid4()).replace("-", "").upper()[:6]
            cert_code = f"CERT-CPP-2026-{cert_uuid}"
            now = datetime.now().isoformat()
            verify_payload = f"{user['id']}:{cert_code}:{now}"
            verification_hash = hashlib.sha256(verify_payload.encode("utf-8")).hexdigest()

            course_name = body.get("courseName", "Khóa học Lập trình C++ Toàn diện")

            cursor.execute("""
                INSERT INTO certificates (id, cert_code, user_id, course_name, final_score, issued_at, verification_hash)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (
                str(uuid.uuid4()),
                cert_code,
                user["id"],
                course_name,
                avg_score,
                now,
                verification_hash
            ))

            # Activity log
            cursor.execute("""
                INSERT INTO activity_logs (id, user_id, action, ip_address, details, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (
                str(uuid.uuid4()),
                user["id"],
                "claim_certificate",
                client_ip,
                f"CertCode: {cert_code}, Score: {avg_score}",
                now
            ))

            conn.commit()
            conn.close()

            return self.send_json(201, {
                "claimed": True,
                "isNew": True,
                "certCode": cert_code,
                "courseName": course_name,
                "studentName": user.get("fullName") or user.get("username"),
                "finalScore": avg_score,
                "issuedAt": now,
                "verificationHash": verification_hash
            })

        # 12. Add Lesson Comment (/api/lessons/{id}/comments)
        if path.startswith("/api/lessons/") and path.endswith("/comments"):
            if not user:
                return self.send_json(401, {"error": "Bạn cần đăng nhập để gửi bình luận thảo luận."})

            lid = path.split("/")[3]
            content = body.get("content", "").strip()
            parent_id = body.get("parentId") or None

            if not content or len(content) < 2:
                return self.send_json(400, {"error": "Nội dung bình luận quá ngắn (tối thiểu 2 ký tự)."})

            now = datetime.now().isoformat()
            cid = "cmt-" + str(uuid.uuid4())[:8]

            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO comments (id, lesson_id, user_id, parent_id, content, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (cid, lid, user["id"], parent_id, content, now))

            cursor.execute("""
                INSERT INTO activity_logs (id, user_id, action, ip_address, details, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (
                str(uuid.uuid4()),
                user["id"],
                "post_comment",
                client_ip,
                f"Lesson: {lid}, CommentId: {cid}",
                now
            ))

            conn.commit()
            conn.close()

            return self.send_json(201, {
                "message": "Đã gửi bình luận thành công!",
                "comment": {
                    "id": cid,
                    "lesson_id": lid,
                    "user_id": user["id"],
                    "parent_id": parent_id,
                    "content": content,
                    "created_at": now,
                    "username": user["username"],
                    "full_name": user.get("fullName") or user["username"],
                    "avatar": user.get("avatar") or "",
                    "role": user.get("role", "student")
                }
            })

        return self.send_json(404, {"error": "Endpoint POST không tồn tại."})

    # ---------------------------------------------------------
    # Routing: PUT
    # ---------------------------------------------------------
    def do_PUT(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        body = self.read_json_body()
        user = self.get_auth_user()

        if body is None:
            return self.send_json(413, {"error": "Dung lượng dữ liệu gửi lên vượt quá giới hạn cho phép (10MB)."})

        # 1. Update Profile (/api/user/profile)
        if path == "/api/user/profile":
            if not user:
                return self.send_json(401, {"error": "Cần đăng nhập."})

            username = body.get("username", user.get("username", "")).strip()
            full_name = body.get("fullName", user.get("fullName", "")).strip() or username
            email = body.get("email", user.get("email", "")).strip().lower()
            avatar = body.get("avatar", user.get("avatar", ""))
            password = body.get("password")

            if avatar and len(avatar) > 5 * 1024 * 1024:
                return self.send_json(400, {"error": "Dung lượng ảnh đại diện vượt quá giới hạn 5MB."})

            conn = get_connection()
            cursor = conn.cursor()
            # Check duplicate email
            if email:
                cursor.execute("SELECT id FROM users WHERE email = ? AND id != ?", (email, user["id"]))
                if cursor.fetchone():
                    conn.close()
                    return self.send_json(400, {"error": "Email này đã được sử dụng bởi tài khoản khác."})

            # Check duplicate username
            if username:
                cursor.execute("SELECT id FROM users WHERE username = ? AND id != ?", (username, user["id"]))
                if cursor.fetchone():
                    conn.close()
                    return self.send_json(400, {"error": "Tên người dùng này đã có người sử dụng."})

            now = datetime.now().isoformat()
            if password and len(password) >= 6:
                pwd_hash = hash_password(password)
                cursor.execute("""
                    UPDATE users
                    SET username = ?, full_name = ?, email = ?, avatar = ?, password_hash = ?, updated_at = ?
                    WHERE id = ?
                """, (username, full_name, email, avatar, pwd_hash, now, user["id"]))
            else:
                cursor.execute("""
                    UPDATE users
                    SET username = ?, full_name = ?, email = ?, avatar = ?, updated_at = ?
                    WHERE id = ?
                """, (username, full_name, email, avatar, now, user["id"]))
            conn.commit()
            conn.close()

            user["username"] = username
            user["fullName"] = full_name
            user["email"] = email
            user["avatar"] = avatar
            return self.send_json(200, {"message": "Cập nhật hồ sơ thành công!", "user": user})

        # 2. Change Password (/api/user/password)
        if path == "/api/user/password":
            if not user:
                return self.send_json(401, {"error": "Cần đăng nhập."})

            old_pass = body.get("oldPassword", "")
            new_pass = body.get("newPassword", "")
            if len(new_pass) < 6:
                return self.send_json(400, {"error": "Mật khẩu mới phải có ít nhất 6 ký tự."})

            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT password_hash FROM users WHERE id = ?", (user["id"],))
            db_user = cursor.fetchone()

            if not verify_password(old_pass, db_user["password_hash"]):
                conn.close()
                return self.send_json(400, {"error": "Mật khẩu hiện tại không chính xác."})

            cursor.execute("UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?", (hash_password(new_pass), datetime.now().isoformat(), user["id"]))
            conn.commit()
            conn.close()
            return self.send_json(200, {"message": "Đổi mật khẩu thành công!"})

        # 3. Admin Update Lesson (/api/lessons/<id>)
        if path.startswith("/api/lessons/"):
            if not user or user["role"] != "admin":
                return self.send_json(403, {"error": "Chỉ Quản trị viên mới có quyền cập nhật."})

            lid = path[len("/api/lessons/"):].strip()
            conn = get_connection()
            cursor = conn.cursor()

            cursor.execute("""
                UPDATE lessons
                SET title = COALESCE(?, title),
                    chapter = COALESCE(?, chapter),
                    description = COALESCE(?, description),
                    level = COALESCE(?, level),
                    duration = COALESCE(?, duration),
                    content = COALESCE(?, content),
                    example = COALESCE(?, example),
                    exercise_title = COALESCE(?, exercise_title),
                    exercise_description = COALESCE(?, exercise_description),
                    starter_code = COALESCE(?, starter_code)
                WHERE id = ?
            """, (
                body.get("title"),
                body.get("chapter"),
                body.get("description"),
                body.get("level"),
                body.get("duration"),
                body.get("content"),
                body.get("example"),
                body.get("exerciseTitle"),
                body.get("exerciseDescription"),
                body.get("starterCode"),
                lid
            ))
            conn.commit()
            conn.close()
            return self.send_json(200, {"message": "Cập nhật bài học thành công!"})

        # 4. Admin Update User Role (/api/admin/users/<id>/role)
        if path.startswith("/api/admin/users/") and path.endswith("/role"):
            if not user or user["role"] != "admin":
                return self.send_json(403, {"error": "Chỉ Quản trị viên mới có quyền thay đổi vai trò người dùng."})

            parts = path.split("/")
            # /api/admin/users/<id>/role -> parts: ['', 'api', 'admin', 'users', '<id>', 'role']
            target_uid = parts[4].strip() if len(parts) >= 6 else ""
            new_role = body.get("role", "").strip().lower()

            if new_role not in ["student", "admin", "moderator"]:
                return self.send_json(400, {"error": "Vai trò không hợp lệ. Chỉ chấp nhận: 'student', 'moderator', 'admin'."})

            if target_uid == user["id"] and new_role != "admin":
                return self.send_json(400, {"error": "Bạn không thể tự hạ quyền Admin của chính mình."})

            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT id, username, role FROM users WHERE id = ?", (target_uid,))
            target_user = cursor.fetchone()
            if not target_user:
                conn.close()
                return self.send_json(404, {"error": "Không tìm thấy người dùng."})

            now = datetime.now().isoformat()
            cursor.execute("UPDATE users SET role = ?, updated_at = ? WHERE id = ?", (new_role, now, target_uid))
            conn.commit()
            conn.close()
            return self.send_json(200, {
                "message": f"Đã cập nhật quyền thành viên '{target_user['username']}' thành: {new_role}.",
                "userId": target_uid,
                "role": new_role
            })

        # 4b. Admin Update User Status (/api/admin/users/<id>/status)
        if path.startswith("/api/admin/users/") and path.endswith("/status"):
            if not user or user["role"] != "admin":
                return self.send_json(403, {"error": "Chỉ Quản trị viên mới có quyền khóa/mở khóa tài khoản."})

            parts = path.split("/")
            target_uid = parts[4].strip() if len(parts) >= 6 else ""
            new_status = body.get("status", "").strip().lower()

            if new_status not in ["active", "suspended"]:
                return self.send_json(400, {"error": "Trạng thái không hợp lệ. Chỉ chấp nhận: 'active', 'suspended'."})

            if target_uid == user["id"] and new_status == "suspended":
                return self.send_json(400, {"error": "Bạn không thể tự khóa tài khoản Admin của chính mình."})

            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT id, username, status FROM users WHERE id = ?", (target_uid,))
            target_user = cursor.fetchone()
            if not target_user:
                conn.close()
                return self.send_json(404, {"error": "Không tìm thấy người dùng."})

            now = datetime.now().isoformat()
            cursor.execute("UPDATE users SET status = ?, updated_at = ? WHERE id = ?", (new_status, now, target_uid))
            conn.commit()
            conn.close()
            action_text = "Mở khóa" if new_status == "active" else "Khóa tạm thời"
            return self.send_json(200, {
                "message": f"Đã {action_text.lower()} tài khoản '{target_user['username']}' thành công.",
                "userId": target_uid,
                "status": new_status
            })

        # 4c. Admin Update User Info (/api/admin/users/<id>)
        if path.startswith("/api/admin/users/"):
            if not user or user["role"] != "admin":
                return self.send_json(403, {"error": "Chỉ Quản trị viên mới có quyền chỉnh sửa tài khoản."})

            target_uid = path[len("/api/admin/users/"):].strip()
            if not target_uid or "/" in target_uid:
                return self.send_json(400, {"error": "Mã người dùng không hợp lệ."})

            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT id, username, email, full_name, role, status FROM users WHERE id = ?", (target_uid,))
            target_user = cursor.fetchone()
            if not target_user:
                conn.close()
                return self.send_json(404, {"error": "Không tìm thấy người dùng."})

            full_name = str(body.get("fullName", target_user["full_name"] or "")).strip()
            email = str(body.get("email", target_user["email"] or "")).strip().lower()
            new_role = str(body.get("role", target_user["role"])).strip().lower()
            new_status = str(body.get("status", target_user["status"] or "active")).strip().lower()
            new_password = str(body.get("password", "")).strip()

            if new_role not in ["student", "moderator", "admin"]:
                conn.close()
                return self.send_json(400, {"error": "Vai trò không hợp lệ."})
            if new_status not in ["active", "suspended"]:
                conn.close()
                return self.send_json(400, {"error": "Trạng thái không hợp lệ."})
            if target_uid == user["id"] and (new_role != "admin" or new_status == "suspended"):
                conn.close()
                return self.send_json(400, {"error": "Bạn không thể tự hạ quyền hoặc tự khóa tài khoản Admin của chính mình."})

            if email and email != (target_user["email"] or "").lower():
                cursor.execute("SELECT id FROM users WHERE email = ? AND id != ?", (email, target_uid))
                if cursor.fetchone():
                    conn.close()
                    return self.send_json(409, {"error": "Email này đã được tài khoản khác sử dụng."})

            now = datetime.now().isoformat()
            if new_password:
                if len(new_password) < 6:
                    conn.close()
                    return self.send_json(400, {"error": "Mật khẩu mới phải có ít nhất 6 ký tự."})
                hashed = hash_password(new_password)
                cursor.execute("""
                    UPDATE users
                    SET full_name = ?, email = ?, role = ?, status = ?, password_hash = ?, updated_at = ?
                    WHERE id = ?
                """, (full_name, email, new_role, new_status, hashed, now, target_uid))
            else:
                cursor.execute("""
                    UPDATE users
                    SET full_name = ?, email = ?, role = ?, status = ?, updated_at = ?
                    WHERE id = ?
                """, (full_name, email, new_role, new_status, now, target_uid))

            conn.commit()
            conn.close()
            log_activity(user["id"], "admin_update_user", f"Cập nhật tài khoản: {target_user['username']}")
            return self.send_json(200, {
                "message": f"Đã cập nhật tài khoản '{target_user['username']}' thành công!",
                "user": {
                    "id": target_uid,
                    "username": target_user["username"],
                    "fullName": full_name,
                    "email": email,
                    "role": new_role,
                    "status": new_status
                }
            })

        # 4b2. Admin Moderate Comment (/api/admin/comments/<id>/status)
        if path.startswith("/api/admin/comments/") and path.endswith("/status"):
            if not user or user["role"] != "admin":
                return self.send_json(403, {"error": "Chỉ Quản trị viên mới có quyền kiểm duyệt bình luận."})
            parts = path.split("/")
            cid = parts[4]
            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT id FROM comments WHERE id = ?", (cid,))
            if not cursor.fetchone():
                conn.close()
                return self.send_json(404, {"error": "Không tìm thấy bình luận."})
            status = body.get("status")
            is_pinned = body.get("isPinned")
            fields = []
            params = []
            if status is not None:
                fields.append("status = ?")
                params.append(status)
            if is_pinned is not None:
                fields.append("is_pinned = ?")
                params.append(1 if is_pinned else 0)
            if fields:
                params.append(cid)
                cursor.execute(f"UPDATE comments SET {', '.join(fields)} WHERE id = ?", tuple(params))
                conn.commit()
            conn.close()
            return self.send_json(200, {"message": "Đã cập nhật trạng thái bình luận thành công!"})

        # 4b3. Admin Update Announcement (/api/admin/announcements/<id>)
        if path.startswith("/api/admin/announcements/"):
            if not user or user["role"] != "admin":
                return self.send_json(403, {"error": "Chỉ Quản trị viên mới có quyền sửa thông báo."})
            aid = path[len("/api/admin/announcements/"):].strip()
            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT id FROM announcements WHERE id = ?", (aid,))
            if not cursor.fetchone():
                conn.close()
                return self.send_json(404, {"error": "Không tìm thấy thông báo."})
            title = body.get("title")
            content = body.get("content")
            ann_type = body.get("type")
            is_active = body.get("isActive")
            fields = []
            params = []
            if title is not None:
                fields.append("title = ?")
                params.append(title.strip())
            if content is not None:
                fields.append("content = ?")
                params.append(content.strip())
            if ann_type is not None:
                fields.append("type = ?")
                params.append(ann_type.strip())
            if is_active is not None:
                fields.append("is_active = ?")
                params.append(1 if is_active else 0)
            if fields:
                params.append(aid)
                cursor.execute(f"UPDATE announcements SET {', '.join(fields)} WHERE id = ?", tuple(params))
                conn.commit()
            conn.close()
            return self.send_json(200, {"message": "Cập nhật thông báo thành công!"})

        # 4d. Admin Grade / Override Submission (/api/admin/submissions/<id>/grade)
        if path.startswith("/api/admin/submissions/") and path.endswith("/grade"):
            if not user or user["role"] not in ["admin", "moderator"]:
                return self.send_json(403, {"error": "Chỉ Quản trị viên và Trợ giảng mới có quyền chấm điểm/phúc khảo."})

            parts = path.split("/")
            sub_id = parts[4].strip() if len(parts) >= 6 else ""
            try:
                new_score = int(body.get("score", 100))
            except Exception:
                new_score = 100
            new_score = min(100, max(0, new_score))
            teacher_fb = body.get("feedback", "").strip()
            new_passed = 1 if (body.get("passed", True) and new_score >= 50) else 0

            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT id, user_id, lesson_id, score, passed FROM submissions WHERE id = ?", (sub_id,))
            sub = cursor.fetchone()
            if not sub:
                conn.close()
                return self.send_json(404, {"error": "Không tìm thấy bài nộp."})

            now = datetime.now().isoformat()
            grader_name = user.get("fullName") or user.get("username") or "Giảng viên"

            cursor.execute("""
                UPDATE submissions 
                SET teacher_score = ?, teacher_feedback = ?, graded_by = ?, graded_at = ?, passed = ?
                WHERE id = ?
            """, (new_score, teacher_fb, grader_name, now, new_passed, sub_id))

            user_id = sub["user_id"]
            lesson_id = sub["lesson_id"]
            cursor.execute("SELECT score, status FROM progress WHERE user_id = ? AND lesson_id = ?", (user_id, lesson_id))
            prog = cursor.fetchone()
            if prog:
                if new_score >= prog["score"]:
                    new_prog_status = "completed" if new_passed else prog["status"]
                    cursor.execute("""
                        UPDATE progress 
                        SET score = ?, status = ?, updated_at = ?
                        WHERE user_id = ? AND lesson_id = ?
                    """, (new_score, new_prog_status, now, user_id, lesson_id))
            else:
                prog_status = "completed" if new_passed else "in_progress"
                cursor.execute("""
                    INSERT INTO progress (id, user_id, lesson_id, status, score, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                """, (f"prog-{uuid.uuid4().hex[:8]}", user_id, lesson_id, prog_status, new_score, now))

            conn.commit()
            conn.close()
            return self.send_json(200, {
                "message": f"Đã ghi đè điểm ({new_score}đ) và cập nhật nhận xét của Giảng viên thành công!",
                "submissionId": sub_id,
                "teacherScore": new_score,
                "teacherFeedback": teacher_fb,
                "gradedBy": grader_name,
                "gradedAt": now
            })

        # 4e. Admin Update Test Case (/api/admin/testcases/<id>)
        if path.startswith("/api/admin/testcases/"):
            if not user or user["role"] != "admin":
                return self.send_json(403, {"error": "Chỉ Quản trị viên mới có quyền sửa test case."})
            tcid = path[len("/api/admin/testcases/"):].strip()
            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT id FROM test_cases WHERE id = ?", (tcid,))
            if not cursor.fetchone():
                conn.close()
                return self.send_json(404, {"error": "Không tìm thấy Test Case."})

            input_data = body.get("inputData")
            expected_output = body.get("expectedOutput")
            is_hidden = body.get("isHidden")
            weight_points = body.get("weightPoints")
            order_num = body.get("orderNum")

            fields = []
            params = []
            if input_data is not None:
                fields.append("input_data = ?")
                params.append(input_data)
            if expected_output is not None:
                fields.append("expected_output = ?")
                params.append(expected_output.strip())
            if is_hidden is not None:
                fields.append("is_hidden = ?")
                params.append(1 if is_hidden else 0)
            if weight_points is not None:
                fields.append("weight_points = ?")
                params.append(int(weight_points))
            if order_num is not None:
                fields.append("order_num = ?")
                params.append(int(order_num))

            if fields:
                params.append(tcid)
                cursor.execute(f"UPDATE test_cases SET {', '.join(fields)} WHERE id = ?", tuple(params))
                conn.commit()
            conn.close()
            return self.send_json(200, {"message": "Đã cập nhật Test Case thành công!"})

        # 5. Admin Update Exercise (/api/admin/exercises/<id>)
        if path.startswith("/api/admin/exercises/"):
            if not user or user["role"] != "admin":
                return self.send_json(403, {"error": "Chỉ Quản trị viên mới có quyền cập nhật bài tập."})

            ex_id = path[len("/api/admin/exercises/"):].strip()
            lesson_id = body.get("lessonId", "").strip()

            conn = get_connection()
            cursor = conn.cursor()

            test_keywords = body.get("testKeywords")
            if isinstance(test_keywords, list):
                test_keywords = json.dumps(test_keywords, ensure_ascii=False)

            if lesson_id:
                cursor.execute("""
                    UPDATE exercises
                    SET title = COALESCE(?, title),
                        level = COALESCE(?, level),
                        difficulty = COALESCE(?, difficulty),
                        points = COALESCE(?, points),
                        description = COALESCE(?, description),
                        starter_code = COALESCE(?, starter_code),
                        expected_output = COALESCE(?, expected_output),
                        hint = COALESCE(?, hint),
                        test_keywords = COALESCE(?, test_keywords),
                        order_num = COALESCE(?, order_num)
                    WHERE id = ? AND lesson_id = ?
                """, (
                    body.get("title"),
                    body.get("level"),
                    body.get("difficulty"),
                    body.get("points"),
                    body.get("description"),
                    body.get("starterCode"),
                    body.get("expectedOutput"),
                    body.get("hint"),
                    test_keywords,
                    body.get("orderNum"),
                    ex_id,
                    lesson_id
                ))
            else:
                cursor.execute("""
                    UPDATE exercises
                    SET title = COALESCE(?, title),
                        level = COALESCE(?, level),
                        difficulty = COALESCE(?, difficulty),
                        points = COALESCE(?, points),
                        description = COALESCE(?, description),
                        starter_code = COALESCE(?, starter_code),
                        expected_output = COALESCE(?, expected_output),
                        hint = COALESCE(?, hint),
                        test_keywords = COALESCE(?, test_keywords),
                        order_num = COALESCE(?, order_num)
                    WHERE id = ?
                """, (
                    body.get("title"),
                    body.get("level"),
                    body.get("difficulty"),
                    body.get("points"),
                    body.get("description"),
                    body.get("starterCode"),
                    body.get("expectedOutput"),
                    body.get("hint"),
                    test_keywords,
                    body.get("orderNum"),
                    ex_id
                ))

            conn.commit()
            conn.close()
            return self.send_json(200, {"message": "Cập nhật bài tập thành công!"})

        return self.send_json(404, {"error": "Endpoint PUT không tồn tại."})

    # ---------------------------------------------------------
    # Routing: DELETE
    # ---------------------------------------------------------
    def do_DELETE(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)
        user = self.get_auth_user()

        # Clear AI Chat History (/api/ai/history)
        if path == "/api/ai/history":
            if not user:
                return self.send_json(401, {"error": "Cần đăng nhập."})
            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("DELETE FROM ai_chat_messages WHERE user_id = ?", (user["id"],))
            conn.commit()
            conn.close()
            return self.send_json(200, {"message": "Đã xóa toàn bộ lịch sử trò chuyện AI."})

        # Admin delete lesson (/api/lessons/<id>)
        if path.startswith("/api/lessons/"):
            if not user or user["role"] != "admin":
                return self.send_json(403, {"error": "Chỉ Quản trị viên mới có quyền xóa bài học."})

            lid = path[len("/api/lessons/"):].strip()
            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("DELETE FROM lessons WHERE id = ?", (lid,))
            conn.commit()
            conn.close()
            return self.send_json(200, {"message": "Đã xóa bài học thành công."})

        # Admin delete comment (/api/admin/comments/<id>)
        if path.startswith("/api/admin/comments/"):
            if not user or user["role"] != "admin":
                return self.send_json(403, {"error": "Chỉ Quản trị viên mới có quyền xóa bình luận."})
            cid = path[len("/api/admin/comments/"):].strip()
            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("DELETE FROM comments WHERE id = ?", (cid,))
            conn.commit()
            conn.close()
            return self.send_json(200, {"message": "Đã xóa bình luận thành công."})

        # Admin delete announcement (/api/admin/announcements/<id>)
        if path.startswith("/api/admin/announcements/"):
            if not user or user["role"] != "admin":
                return self.send_json(403, {"error": "Chỉ Quản trị viên mới có quyền xóa thông báo."})
            aid = path[len("/api/admin/announcements/"):].strip()
            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("DELETE FROM announcements WHERE id = ?", (aid,))
            conn.commit()
            conn.close()
            return self.send_json(200, {"message": "Đã xóa thông báo thành công."})

        # Admin Delete Test Case (/api/admin/testcases/<id>)
        if path.startswith("/api/admin/testcases/"):
            if not user or user["role"] != "admin":
                return self.send_json(403, {"error": "Chỉ Quản trị viên mới có quyền xóa test case."})
            tcid = path[len("/api/admin/testcases/"):].strip()
            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("DELETE FROM test_cases WHERE id = ?", (tcid,))
            conn.commit()
            conn.close()
            return self.send_json(200, {"message": "Đã xóa Test Case thành công."})

        # Admin delete exercise (/api/admin/exercises/<id>?lessonId=...)
        if path.startswith("/api/admin/exercises/"):
            if not user or user["role"] != "admin":
                return self.send_json(403, {"error": "Chỉ Quản trị viên mới có quyền xóa bài tập."})

            ex_id = path[len("/api/admin/exercises/"):].strip()
            lesson_id = query.get("lessonId", [""])[0].strip()

            conn = get_connection()
            cursor = conn.cursor()
            if lesson_id:
                cursor.execute("DELETE FROM exercises WHERE id = ? AND lesson_id = ?", (ex_id, lesson_id))
            else:
                cursor.execute("DELETE FROM exercises WHERE id = ?", (ex_id,))
            conn.commit()
            conn.close()
            return self.send_json(200, {"message": "Đã xóa bài tập thành công."})

        # Admin delete user (/api/admin/users/<id>)
        if path.startswith("/api/admin/users/"):
            if not user or user["role"] != "admin":
                return self.send_json(403, {"error": "Chỉ Quản trị viên mới có quyền xóa người dùng."})

            uid = path[len("/api/admin/users/"):].strip()
            if uid == user["id"]:
                return self.send_json(400, {"error": "Không thể xóa chính tài khoản của bạn."})

            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT id, username FROM users WHERE id = ?", (uid,))
            target = cursor.fetchone()
            if not target:
                conn.close()
                return self.send_json(404, {"error": "Không tìm thấy người dùng."})

            for tbl in ["sessions", "progress", "submissions", "settings", "certificates", "user_achievements", "comments", "activity_logs", "ai_chat_messages"]:
                try:
                    cursor.execute(f"DELETE FROM {tbl} WHERE user_id = ?", (uid,))
                except Exception:
                    pass
            try:
                cursor.execute("DELETE FROM announcements WHERE author_id = ?", (uid,))
            except Exception:
                pass
            cursor.execute("DELETE FROM users WHERE id = ?", (uid,))
            conn.commit()
            conn.close()
            log_activity(user["id"], "admin_delete_user", f"Xóa tài khoản: {target['username']}")
            return self.send_json(200, {"message": "Đã xóa người dùng thành công."})

        return self.send_json(404, {"error": "Endpoint DELETE không tồn tại."})

def run_server(port=PORT):
    """Initializes DB and runs the HTTP server with port fallback."""
    init_db()
    current_port = port
    httpd = None

    for p in [port, port + 1, port + 2]:
        try:
            server_address = ("", p)
            httpd = ThreadingHTTPServer(server_address, CodeLearnHandler)
            current_port = p
            break
        except OSError as e:
            if "10048" in str(e) or "Address already in use" in str(e):
                continue
            raise

    if httpd is None:
        print(f">> [LỖI] Cổng {port}, {port+1}, {port+2} đều đang bận!", flush=True)
        return

    compiler_ver = get_compiler_version()

    print("=" * 60, flush=True)
    print(">> CODELEARN C++ BACKEND SERVER IS RUNNING!", flush=True)
    print("=" * 60, flush=True)
    print(f"[*] Web & REST API:   http://localhost:{current_port}", flush=True)
    print(f"[*] Serving Files:    {BASE_DIR}", flush=True)
    print(f"[*] SQLite Database:  {os.path.join(BASE_DIR, 'backend', 'database.db')}", flush=True)
    print(f"[*] C++ Compiler:     {compiler_ver}", flush=True)
    print("=" * 60, flush=True)
    print("Nhan Ctrl + C de dung may chu.\n", flush=True)

    # Auto-checkpoint SQLite WAL to main database.db periodically and on shutdown
    atexit.register(checkpoint_db)

    def _handle_sig(signum, frame):
        checkpoint_db()
        if httpd:
            try:
                httpd.server_close()
            except Exception:
                pass
        sys.exit(0)

    try:
        signal.signal(signal.SIGINT, _handle_sig)
        signal.signal(signal.SIGTERM, _handle_sig)
    except Exception:
        pass

    def _periodic_db_checkpoint():
        while True:
            time.sleep(25)
            checkpoint_db()

    ckpt_thread = threading.Thread(target=_periodic_db_checkpoint, daemon=True)
    ckpt_thread.start()

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n>> May chu da dung an toan.", flush=True)
    finally:
        checkpoint_db()
        httpd.server_close()

if __name__ == "__main__":
    run_server()
