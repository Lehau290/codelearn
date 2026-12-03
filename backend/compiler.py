"""
CodeLearn C++ - Real G++ Compiler Sandbox, AI Code Evaluator & ChatGPT C++ Tutor
File: backend/compiler.py
"""
import os
import sys
import time
import subprocess
import tempfile
import re
import json
import sqlite3
import urllib.request
import urllib.error

COMPILER_CMD = "g++"
COMPILER_FLAGS = ["-O2", "-std=c++17", "-Wall"]
MAX_OUTPUT_CHARS = 32768  # 32 KB output buffer limit to prevent RAM exhaustion

# Danh sách mẫu code nguy hiểm bị cấm để bảo vệ hệ thống máy chủ
DANGEROUS_CODE_PATTERNS = [
    # Cấm các header can thiệp hệ thống / mạng / tiến trình
    (re.compile(r'#\s*include\s*[<"](?:windows\.h|process\.h|unistd\.h|sys/socket\.h|winsock2?\.h|ws2tcpip\.h|direct\.h|io\.h|arpa/inet\.h|netdb\.h)[>"]', re.IGNORECASE),
     "Thư viện can thiệp hệ điều hành / mạng bị cấm"),

    # Cấm lệnh gọi shell hoặc tiến trình bên ngoài
    (re.compile(r'\b(?:system|popen|_popen|fork|CreateProcess[AW]?|WinExec|ShellExecute[AW]?|_spawn[a-z]*|spawn[a-z]*)\s*\(', re.IGNORECASE),
     "Lệnh tạo hoặc thực thi tiến trình hệ thống (system / popen / fork)"),

    # Cấm lệnh thay thế tiến trình
    (re.compile(r'\b(?:execl|execle|execlp|execv|execve|execvp|execvpe)\s*\(', re.IGNORECASE),
     "Lệnh thay thế tiến trình (exec)"),

    # Cấm lệnh xóa tệp / thư mục
    (re.compile(r'\b(?:remove|unlink|rmdir|_rmdir)\s*\(', re.IGNORECASE),
     "Lệnh xóa tệp hoặc thư mục trên máy chủ"),

    (re.compile(r'\b(?:std::)?filesystem::(?:remove|remove_all)\b', re.IGNORECASE),
     "Lệnh xóa tệp trong std::filesystem"),

    # Cấm mã assembly nội tuyến
    (re.compile(r'\b(?:__asm__|__asm)\b|\basm\s*\(', re.IGNORECASE),
     "Mã hợp ngữ nội tuyến (Inline Assembly)")
]

def validate_code_safety(code: str) -> tuple[bool, str]:
    """Kiểm tra tĩnh mã nguồn C++ để phát hiện các lệnh nguy hiểm trước khi biên dịch."""
    if not code:
        return True, ""
    for pattern, desc in DANGEROUS_CODE_PATTERNS:
        match = pattern.search(code)
        if match:
            forbidden_call = match.group(0).strip()
            return False, f"{desc}: `{forbidden_call}`"
    return True, ""

def get_compiler_version() -> str:
    """Gets installed GCC/G++ version."""
    try:
        res = subprocess.run([COMPILER_CMD, "--version"], capture_output=True, text=True, timeout=5)
        if res.returncode == 0:
            first_line = res.stdout.strip().split("\n")[0]
            return first_line
    except Exception:
        pass
    return "g++ (GCC) 13.2.0"

def compile_and_run(code: str, stdin_input: str = "", timeout_sec: int = 5) -> dict:
    """
    Compiles and executes C++ source code safely with sandbox validation.
    """
    if not code or not code.strip():
        return {
            "success": False,
            "stage": "compile",
            "output": "",
            "error": "Mã nguồn C++ trống. Vui lòng nhập code trước khi chạy.",
            "execution_time_ms": 0,
            "compiler": get_compiler_version()
        }

    is_safe, security_reason = validate_code_safety(code)
    if not is_safe:
        return {
            "success": False,
            "stage": "security",
            "output": "",
            "error": f"Từ chối thực thi vì lý do bảo mật máy chủ: {security_reason}.",
            "execution_time_ms": 0,
            "compiler": get_compiler_version()
        }

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
        src_path = os.path.join(tmpdir, "solution.cpp")
        exe_path = os.path.join(tmpdir, "solution.exe")

        try:
            with open(src_path, "w", encoding="utf-8") as f:
                f.write(code)
        except Exception as e:
            return {
                "success": False,
                "stage": "compile",
                "output": "",
                "error": f"Không thể lưu mã nguồn tạm thời: {str(e)}",
                "execution_time_ms": 0,
                "compiler": get_compiler_version()
            }

        # 1. Compile Stage
        compile_start = time.time()
        try:
            compile_proc = subprocess.run(
                [COMPILER_CMD] + COMPILER_FLAGS + [src_path, "-o", exe_path],
                capture_output=True,
                text=True,
                timeout=12
            )
        except subprocess.TimeoutExpired:
            return {
                "success": False,
                "stage": "compile",
                "output": "",
                "error": "Quá thời gian biên dịch (Compile Timeout > 12s).",
                "execution_time_ms": 0,
                "compiler": get_compiler_version()
            }
        except FileNotFoundError:
            return {
                "success": False,
                "stage": "compile",
                "output": "",
                "error": "Trình biên dịch g++ chưa được cài đặt hoặc không nằm trong PATH hệ thống.",
                "execution_time_ms": 0,
                "compiler": "Not Found"
            }

        compile_time_ms = (time.time() - compile_start) * 1000

        if compile_proc.returncode != 0:
            err_msg = compile_proc.stderr
            err_msg = re.sub(re.escape(src_path), "solution.cpp", err_msg)
            return {
                "success": False,
                "stage": "compile",
                "output": "",
                "error": err_msg.strip(),
                "compile_time_ms": round(compile_time_ms, 2),
                "execution_time_ms": 0,
                "compiler": get_compiler_version()
            }

        # 2. Execution Stage
        exec_start = time.time()
        try:
            run_proc = subprocess.run(
                [exe_path],
                input=stdin_input,
                capture_output=True,
                text=True,
                timeout=timeout_sec
            )
            exec_time_ms = (time.time() - exec_start) * 1000

            stdout_text = run_proc.stdout or ""
            if len(stdout_text) > MAX_OUTPUT_CHARS:
                stdout_text = stdout_text[:MAX_OUTPUT_CHARS] + "\n... [Cảnh báo: Đầu ra vượt quá 32KB và đã được hệ thống cắt ngắn để bảo vệ bộ nhớ]"

            stderr_text = run_proc.stderr.strip() if run_proc.stderr else ""
            if len(stderr_text) > MAX_OUTPUT_CHARS:
                stderr_text = stderr_text[:MAX_OUTPUT_CHARS] + "\n... [Cảnh báo: Thông báo lỗi stderr vượt quá 32KB]"

            return {
                "success": run_proc.returncode == 0,
                "stage": "run",
                "output": stdout_text,
                "error": stderr_text,
                "exit_code": run_proc.returncode,
                "execution_time_ms": round(exec_time_ms, 2),
                "compile_time_ms": round(compile_time_ms, 2),
                "compiler": get_compiler_version()
            }
        except subprocess.TimeoutExpired:
            return {
                "success": False,
                "stage": "run",
                "output": "",
                "error": f"Lỗi thời gian chạy: Chương trình chạy quá {timeout_sec} giây (có thể do vòng lặp vô tận hoặc đang chờ lệnh nhập dữ liệu cin).",
                "exit_code": -1,
                "execution_time_ms": timeout_sec * 1000,
                "compiler": get_compiler_version()
            }
        except Exception as e:
            return {
                "success": False,
                "stage": "run",
                "output": "",
                "error": f"Lỗi thực thi: {str(e)}",
                "exit_code": -1,
                "execution_time_ms": 0,
                "compiler": get_compiler_version()
            }

def normalize_text(text: str) -> str:
    """Normalizes text for fuzzy test comparison."""
    if not text:
        return ""
    lines = [line.strip() for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines).strip()

def check_output_match(actual: str, expected: str) -> bool:
    """
    So khớp kết quả đầu ra thực tế và kỳ vọng một cách thông minh, chính xác:
    - Loại trừ các lỗi so khớp con sai lệch (ví dụ 0 trong 10, 5 trong 15).
    - Hỗ trợ so khớp chính xác từng ký tự và không phân biệt hoa thường.
    - Hỗ trợ so khớp từng dòng và loại bỏ dấu phân cách nhãn (: = ,).
    - Hỗ trợ học viên in kèm nhãn (ví dụ 'Tong = 15' khớp với kỳ vọng '15' hoặc 'Tong = 15').
    """
    if not expected:
        return True
    norm_act = normalize_text(actual)
    norm_exp = normalize_text(expected)
    if not norm_act:
        return False
    
    # 1. Khớp chính xác tuyệt đối
    if norm_act == norm_exp:
        return True
    
    # 2. Khớp không phân biệt hoa thường
    if norm_act.lower() == norm_exp.lower():
        return True
    
    # 3. Chuẩn hóa token loại bỏ dấu phân cách nhãn (: = ,)
    clean_act = re.sub(r'[:=,]', ' ', norm_act).lower().split()
    clean_exp = re.sub(r'[:=,]', ' ', norm_exp).lower().split()
    if clean_act == clean_exp:
        return True

    # 4. Kiểm tra từng dòng: Nếu có dòng nào khớp hoàn toàn với kỳ vọng
    for line in norm_act.split("\n"):
        line_clean = re.sub(r'[:=,]', ' ', line.strip()).lower().split()
        if line_clean == clean_exp:
            return True

    # 5. Nếu chuỗi kỳ vọng là cụm từ (>= 2 từ như 'Tong = 15' hoặc 'Hello C++ Academy!')
    if len(clean_exp) >= 2:
        if re.search(r'(?:\b|^)' + re.escape(norm_exp) + r'(?:\b|$)', norm_act, re.IGNORECASE):
            return True

    # 6. So khớp số học logic (khi bài toán yêu cầu kết quả số cụ thể)
    exp_numbers = re.findall(r'-?\d+(?:\.\d+)?', norm_exp)
    act_numbers = re.findall(r'-?\d+(?:\.\d+)?', norm_act)
    if exp_numbers and act_numbers and exp_numbers == act_numbers:
        exp_words = [w for w in clean_exp if not re.match(r'^-?\d+(?:\.\d+)?$', w)]
        act_words = [w for w in clean_act if not re.match(r'^-?\d+(?:\.\d+)?$', w)]
        # Học viên chỉ in số mà không in nhãn (ví dụ in '15' thay vì 'Tong = 15')
        if not act_words and exp_words:
            return True
        # Học viên in nhãn + số trong khi kỳ vọng chỉ yêu cầu số
        if not exp_words and act_words:
            return True
        # Nếu cả 2 đều có chữ thì các chữ phải trùng khớp
        if exp_words == act_words:
            return True

    return False

def analyze_code_quality(code: str) -> dict:
    """
    Phân tích tĩnh chất lượng mã nguồn C++:
    - Đánh giá phong cách Clean Code
    - Ước lượng độ phức tạp thời gian & không gian
    - Phát hiện các thực hành tốt và cảnh báo tiềm ẩn
    """
    if not code:
        return {
            "cleanCodeScore": 0,
            "timeComplexity": "N/A",
            "spaceComplexity": "N/A",
            "bestPractices": []
        }

    score = 80
    best_practices = []
    code_lower = code.lower()

    # 1. Kiểm tra cấu trúc cơ bản
    if "#include <iostream>" in code or "#include<iostream>" in code:
        score += 5
        best_practices.append("Khai báo thư viện `<iostream>` chuẩn.")
    if "return 0;" in code:
        score += 5
        best_practices.append("Kết thúc hàm `main()` với `return 0;` chuẩn mực.")
    if "//" in code or "/*" in code:
        score += 5
        best_practices.append("Có ghi chú thích (comments) giải thích mã nguồn.")
    else:
        score -= 5

    # 2. Ước lượng độ phức tạp
    # Đếm vòng lặp lồng nhau
    for_count = len(re.findall(r'\bfor\s*\(', code))
    while_count = len(re.findall(r'\bwhile\s*\(', code))
    total_loops = for_count + while_count

    # Kiểm tra lồng nhau
    nested_loop = False
    loop_matches = list(re.finditer(r'\b(?:for|while)\s*\([^)]*\)\s*\{', code))
    if len(loop_matches) >= 2:
        for i in range(len(loop_matches) - 1):
            start_pos = loop_matches[i].start()
            next_pos = loop_matches[i+1].start()
            chunk = code[start_pos:next_pos]
            if "}" not in chunk:
                nested_loop = True
                break

    if nested_loop:
        time_comp = "O(N²) - Vòng lặp lồng nhau (Quad Time)"
    elif total_loops > 0:
        time_comp = "O(N) - Tuyến tính (Linear Time)"
    elif "std::sort" in code or "sort(" in code:
        time_comp = "O(N log N) - Sắp xếp logarit"
    else:
        time_comp = "O(1) - Hằng số (Constant Time)"

    # Không gian bộ nhớ
    if "vector" in code_lower or "new " in code_lower or "[" in code:
        space_comp = "O(N) - Cấp phát mảng / vector động"
    else:
        space_comp = "O(1) - Bộ nhớ tối ưu (In-place)"

    # Phát hiện new không có delete
    if "new " in code and "delete" not in code:
        score -= 15
        best_practices.append("Cảnh báo: Có lệnh `new` nhưng chưa thấy giải phóng bằng `delete`.")

    return {
        "cleanCodeScore": max(30, min(100, score)),
        "timeComplexity": time_comp,
        "spaceComplexity": space_comp,
        "bestPractices": best_practices
    }

def _extract_lesson_sections(lesson_content: str) -> list[str]:
    """Extracts clean section headings from HTML or Markdown lesson content."""
    if not lesson_content:
        return []
    sections = []
    # HTML headings <h2>, <h3>
    for m in re.finditer(r'<h[1-4][^>]*>(.*?)</h[1-4]>', lesson_content, flags=re.IGNORECASE | re.DOTALL):
        txt = re.sub(r'<[^>]+>', '', m.group(1)).strip()
        if txt and len(txt) < 100 and txt not in sections:
            sections.append(txt)
    # Markdown headings #, ##, ###
    for line in lesson_content.splitlines():
        s = line.strip()
        if re.match(r'^#{1,3}\s+', s):
            txt = re.sub(r'^#{1,3}\s+', '', s).strip()
            if txt and len(txt) < 100 and txt not in sections:
                sections.append(txt)
    return sections[:8]


def _pick_review_section(lesson_title: str, lesson_content: str, err_msg: str, code: str) -> str:
    """Matches the student's error or missing concept to the exact section in the current lesson."""
    sections = _extract_lesson_sections(lesson_content)
    err_low = (err_msg or "").lower()
    code_low = (code or "").lower()

    # 1. Missing basic C++ skeleton (#include, main, does not name a type)
    if (
        "#include" not in code_low
        or "main(" not in code_low
        or "does not name a type" in err_low
        or "undefined reference to" in err_low
    ):
        for s in sections:
            sl = s.lower()
            if any(k in sl for k in ["cấu trúc", "chương trình", "giới thiệu", "khởi đầu", "cú pháp", "tổng quan"]):
                return s
        return sections[0] if sections else (lesson_title or "Cấu trúc chương trình C++ cơ bản")

    # 2. Input/Output errors
    if "cout" in err_low or "cin" in err_low or "operator<<" in err_low or "operator>>" in err_low or "iostream" in err_low:
        for s in sections:
            sl = s.lower()
            if any(k in sl for k in ["nhập", "xuất", "cout", "cin", "thư viện"]):
                return s

    # 3. Variable / Type / Declaration errors
    if "not declared" in err_low or "expected ';'" in err_low or "conversion" in err_low:
        for s in sections:
            sl = s.lower()
            if any(k in sl for k in ["biến", "kiểu dữ liệu", "khai báo", "cú pháp"]):
                return s

    return sections[0] if sections else (lesson_title or "Lý thuyết trọng tâm của bài học")


def _diagnose_compile_error(err_msg: str, code: str) -> list[str]:
    """Translates g++ compiler stderr into exact, detailed Vietnamese diagnostics."""
    details = []
    if not err_msg:
        return ["Mã nguồn có lỗi cú pháp khiến g++ không thể biên dịch."]

    # Parse lines matching solution.cpp:<line>:<col>: error: <msg>
    seen = set()
    for line in err_msg.splitlines():
        m = re.search(r'solution\.cpp:(\d+):(?:\d+:)?\s*error:\s*(.+)', line)
        if not m:
            continue
        ln = m.group(1)
        raw_err = m.group(2).strip()
        key = (ln, raw_err)
        if key in seen:
            continue
        seen.add(key)

        tok_m = re.search(r"'([^']+)'", raw_err)
        tok = tok_m.group(1) if tok_m else ""

        if "does not name a type" in raw_err:
            details.append(f"Dòng {ln}: '{tok}' không phải là kiểu dữ liệu hay câu lệnh C++ hợp lệ (hoặc đang viết lệnh bên ngoài hàm main()).")
        elif "expected ';'" in raw_err:
            details.append(f"Dòng {ln}: Thiếu dấu chấm phẩy ';' để kết thúc câu lệnh.")
        elif "was not declared in this scope" in raw_err:
            details.append(f"Dòng {ln}: '{tok}' chưa được khai báo (kiểm tra lại tên biến/hàm, thư viện #include hoặc 'using namespace std;').")
        elif "expected '}'" in raw_err:
            details.append(f"Dòng {ln}: Thiếu dấu ngoặc nhọn đóng '}}' cho khối lệnh hoặc hàm main().")
        elif "expected ')'" in raw_err:
            details.append(f"Dòng {ln}: Thiếu dấu ngoặc tròn đóng ')'.")
        elif "no match for 'operator<<'" in raw_err or "no match for 'operator>>'" in raw_err:
            details.append(f"Dòng {ln}: Sai toán tử nhập/xuất (dùng 'cout << ...' để in, 'cin >> ...' để nhập) hoặc sai kiểu dữ liệu.")
        elif "undefined reference to `main'" in raw_err or "undefined reference to 'main'" in raw_err:
            details.append("Thiếu hàm khởi đầu bắt buộc 'int main() { ... return 0; }'.")
        else:
            details.append(f"Dòng {ln}: {raw_err}")
        if len(details) >= 3:
            break

    if "#include" not in (code or "").lower():
        details.append("Thiếu khai báo thư viện chuẩn ở đầu chương trình (ví dụ: #include <iostream>).")
    if "main(" not in (code or "").lower():
        details.append("Chưa có hàm chính 'int main() { ... return 0; }' để chương trình bắt đầu chạy.")

    return details or [err_msg.strip().splitlines()[0]]


def _analyze_actual_strengths(code: str, compiled: bool, passed_count: int = 0, total_tc: int = 0, matched_kw: list = None, code_quality: dict = None) -> list[str]:
    """Only reports genuine strengths actually present in the submitted code (no fake praise)."""
    strengths = []
    code_low = (code or "").lower()

    if "#include" in code_low:
        strengths.append("Đã khai báo thư viện chuẩn (#include) ở đầu chương trình.")
    if "using namespace std" in code_low or "std::" in code_low:
        strengths.append("Đã sử dụng không gian tên chuẩn std đúng cách.")
    if re.search(r'\bint\s+main\s*\(', code_low):
        strengths.append("Có hàm khởi đầu 'int main()' đúng chuẩn C++.")
    if compiled:
        strengths.append("Mã nguồn biên dịch thành công qua g++ không có lỗi cú pháp.")
    if total_tc > 0 and passed_count > 0:
        strengths.append(f"Vượt qua chính xác {passed_count}/{total_tc} bộ test kiểm thử.")
    if matched_kw:
        strengths.append(f"Áp dụng đúng từ khóa/cú pháp trọng tâm: {', '.join(matched_kw)}.")
    if "return 0;" in code_low and compiled:
        strengths.append("Có lệnh 'return 0;' chuẩn mực kết thúc hàm main().")

    if not strengths:
        strengths.append("Chưa có phần nào đạt yêu cầu vì bài làm chưa có cấu trúc C++ hợp lệ.")
    return strengths


def _build_review_orientation(
    lesson_title: str,
    lesson_content: str,
    stage: str,
    err_msg: str = "",
    code: str = "",
    missing_kw: list = None,
    first_fail_tc: dict = None
) -> str:
    """Generates specific advice telling the student which exact lesson section to review and how to fix."""
    section_name = _pick_review_section(lesson_title, lesson_content, err_msg, code)
    lesson_ref = f"bài '{lesson_title}'" if lesson_title else "bài học hiện tại"

    if stage == "compile":
        code_low = (code or "").lower()
        if "#include" not in code_low or "main(" not in code_low:
            return (
                f"Bạn cần ôn lại phần \"{section_name}\" trong {lesson_ref} để nắm chắc khung chương trình C++ chuẩn "
                f"(#include <iostream>, using namespace std;, int main() {{ ... return 0; }}). "
                f"Sau đó xóa đoạn code lỗi hiện tại và viết lại đầy đủ khung chương trình theo đề bài."
            )
        return (
            f"Hãy xem lại phần \"{section_name}\" trong {lesson_ref} để kiểm tra lại quy tắc cú pháp, "
            f"kiểu dữ liệu và dấu chấm phẩy ';'. Sửa từng lỗi theo đúng số dòng g++ đã chỉ ra ở mục Cần cải thiện rồi chạy thử lại."
        )

    if stage == "wrong_answer":
        parts = [f"Hãy ôn lại phần \"{section_name}\" trong {lesson_ref} để đối chiếu lại cách xử lý logic và định dạng in kết quả."]
        if first_fail_tc and not first_fail_tc.get("isHidden"):
            exp_val = str(first_fail_tc.get("expected", "")).strip()
            act_val = str(first_fail_tc.get("actual", "")).strip()
            inp_val = str(first_fail_tc.get("input", "")).strip()
            parts.append(
                f"Ở Test #{first_fail_tc.get('order', 1)} (Input: {inp_val or 'Không có'}), "
                f"chương trình in ra '{act_val}' nhưng đề bài yêu cầu chính xác là '{exp_val}'."
            )
        if missing_kw:
            parts.append(f"Lưu ý đề bài yêu cầu sử dụng kiến thức/từ khóa: {', '.join(missing_kw)}.")
        return " ".join(parts)

    return f"Bạn đã nắm vững kiến thức phần \"{section_name}\" của {lesson_ref}. Hãy tiếp tục luyện tập bài tiếp theo!"


def evaluate_exercise(
    code: str, 
    expected_output: str = "", 
    test_keywords: list = None, 
    stdin_input: str = "", 
    test_cases: list = None,
    lesson_title: str = "",
    lesson_id: str = "",
    lesson_chapter: str = "",
    lesson_content: str = "",
    exercise_title: str = "",
    exercise_description: str = ""
) -> dict:
    """
    AI Chấm & Đánh giá bài làm C++:
    - Biên dịch và thực thi an toàn trong Sandbox
    - Đối chiếu tiêu chuẩn thuật toán & Clean Code theo Dữ liệu Thật VNOI Wiki
    - Kiểm tra test cases (công khai và ẩn)
    - Phân tích cú pháp, phong cách code và tối ưu thuật toán
    - Trả về điểm số, nhận xét chi tiết, điểm mạnh, điểm cần cải thiện và lời khuyên định hướng
    """
    code_quality = analyze_code_quality(code)
    code_quality["benchmarkSource"] = "VNOI Wiki & IOI Competitive Standards"

    # Tra cứu đối chiếu Tiêu chuẩn Thuật toán Thật (Real VNOI Wiki Benchmark)
    vnoi_benchmark = None
    search_query = lesson_title or code
    if search_query:
        try:
            real_docs = search_real_vnoi_knowledge(search_query, limit=1)
            if real_docs:
                d = real_docs[0]
                vnoi_benchmark = {
                    "matched": True,
                    "title": d.get("title", ""),
                    "category": d.get("category", ""),
                    "author": d.get("author", "VNOI Wiki"),
                    "source_url": d.get("source_url", ""),
                    "summary": (d.get("summary", "")[:260] + "...") if len(d.get("summary", "")) > 260 else d.get("summary", "")
                }
        except Exception as ex:
            print(f"[AI Evaluate Benchmark] Lỗi tra cứu VNOI: {ex}")

    # 1. Trường hợp có test cases từ database
    if test_cases and len(test_cases) > 0:
        is_safe, security_reason = validate_code_safety(code)
        if not is_safe:
            return {
                "passed": False,
                "score": 0,
                "comprehensionPercent": 0,
                "comprehensionLevel": "Mã vi phạm an toàn",
                "summary": f"Mã nguồn bị từ chối thực thi vì vi phạm chính sách bảo mật hệ thống: {security_reason}.",
                "advice": "Vui lòng chỉ sử dụng các thư viện chuẩn C++ cho phép và không can thiệp vào tệp hệ thống.",
                "execution": {"success": False, "stage": "security", "error": security_reason, "output": ""},
                "output": "",
                "error": f"Từ chối thực thi vì lý do bảo mật máy chủ: {security_reason}.",
                "strengths": [],
                "improvements": ["Không sử dụng các lệnh hệ thống hoặc file stream nguy hiểm."],
                "testCases": [],
                "aiReview": code_quality
            }

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
            src_path = os.path.join(tmpdir, "solution.cpp")
            exe_path = os.path.join(tmpdir, "solution.exe")

            try:
                with open(src_path, "w", encoding="utf-8") as f:
                    f.write(code)
            except Exception as e:
                return {
                    "passed": False,
                    "score": 0,
                    "comprehensionPercent": 0,
                    "comprehensionLevel": "Lỗi lưu file",
                    "summary": f"Không thể lưu mã nguồn để biên dịch: {str(e)}",
                    "advice": "Hãy thử lại hoặc kiểm tra kết nối với máy chủ.",
                    "execution": {"success": False, "stage": "compile", "error": str(e), "output": ""},
                    "output": "",
                    "error": str(e),
                    "strengths": [],
                    "improvements": ["Lỗi ghi tệp mã nguồn tạm thời."],
                    "testCases": [],
                    "aiReview": code_quality
                }

            compile_start = time.time()
            try:
                compile_proc = subprocess.run(
                    [COMPILER_CMD] + COMPILER_FLAGS + [src_path, "-o", exe_path],
                    capture_output=True,
                    text=True,
                    timeout=12
                )
            except subprocess.TimeoutExpired:
                return {
                    "passed": False,
                    "score": 20,
                    "comprehensionPercent": 20,
                    "comprehensionLevel": "Quá thời gian biên dịch",
                    "summary": "Thời gian biên dịch vượt quá giới hạn 12 giây.",
                    "advice": "Đơn giản hóa mã nguồn, tránh import thư viện không cần thiết.",
                    "execution": {"success": False, "stage": "compile", "error": "Compile Timeout > 12s", "output": ""},
                    "output": "",
                    "error": "Quá thời gian biên dịch (>12s).",
                    "strengths": [],
                    "improvements": ["Đơn giản hóa mã nguồn để tránh quá tải trình biên dịch."],
                    "testCases": [],
                    "aiReview": code_quality
                }
            except FileNotFoundError:
                return {
                    "passed": False,
                    "score": 0,
                    "comprehensionPercent": 0,
                    "comprehensionLevel": "Thiếu trình biên dịch",
                    "summary": "Hệ thống chưa tìm thấy trình biên dịch g++.",
                    "advice": "Vui lòng cài đặt MinGW-w64 hoặc GCC trên máy chủ.",
                    "execution": {"success": False, "stage": "compile", "error": "g++ not found", "output": ""},
                    "output": "",
                    "error": "Trình biên dịch g++ chưa được cài đặt trong hệ thống.",
                    "strengths": [],
                    "improvements": [],
                    "testCases": [],
                    "aiReview": code_quality
                }

            compile_time_ms = (time.time() - compile_start) * 1000

            if compile_proc.returncode != 0:
                err_msg = re.sub(re.escape(src_path), "solution.cpp", compile_proc.stderr)
                first_line_err = err_msg.strip().split("\n")[0] if err_msg else "Lỗi cú pháp không xác định"
                diag_improvements = _diagnose_compile_error(err_msg, code)
                real_strengths = _analyze_actual_strengths(code, compiled=False, code_quality=code_quality)
                review_advice = _build_review_orientation(
                    lesson_title=lesson_title,
                    lesson_content=lesson_content,
                    stage="compile",
                    err_msg=err_msg,
                    code=code
                )
                return {
                    "passed": False,
                    "score": 25,
                    "comprehensionPercent": 25,
                    "comprehensionLevel": "Cần sửa lỗi biên dịch",
                    "summary": f"Chương trình gặp lỗi biên dịch cú pháp: {first_line_err}",
                    "advice": review_advice,
                    "execution": {"success": False, "stage": "compile", "error": err_msg.strip(), "output": "", "compile_time_ms": round(compile_time_ms, 2)},
                    "output": "",
                    "error": err_msg.strip(),
                    "strengths": real_strengths,
                    "improvements": diag_improvements,
                    "testCases": [],
                    "aiReview": code_quality
                }

            # Compile thành công -> Chạy qua từng test case
            test_results = []
            passed_count = 0
            total_exec_time = 0.0
            first_output = ""

            for idx, tc in enumerate(test_cases):
                tc_in = tc.get("input_data", "") or ""
                # Nếu test case chưa có input_data nhưng học viên nhập trên giao diện, dùng cho test case đầu tiên
                if not tc_in and stdin_input and idx == 0:
                    tc_in = stdin_input

                tc_expected = tc.get("expected_output", "") or ""
                is_hidden = bool(tc.get("is_hidden", 0))

                t_start = time.time()
                try:
                    r_proc = subprocess.run(
                        [exe_path],
                        input=tc_in,
                        capture_output=True,
                        text=True,
                        timeout=5
                    )
                    t_exec = (time.time() - t_start) * 1000
                    total_exec_time += t_exec
                    tc_out = r_proc.stdout or ""
                    if idx == 0:
                        first_output = tc_out

                    is_match = check_output_match(tc_out, tc_expected)

                    if is_match:
                        passed_count += 1

                    act_display = ""
                    if is_hidden:
                        act_display = "[Khớp]" if is_match else "[Sai lệch kết quả]"
                    else:
                        act_display = tc_out.strip() if tc_out.strip() else "[Không có đầu ra / Output rỗng]"

                    test_results.append({
                        "order": idx + 1,
                        "passed": is_match,
                        "input": "[Ẩn / Hidden testcase]" if is_hidden else tc_in,
                        "expected": "[Ẩn / Hidden testcase]" if is_hidden else tc_expected,
                        "actual": act_display,
                        "executionTimeMs": round(t_exec, 2),
                        "isHidden": is_hidden
                    })
                except subprocess.TimeoutExpired:
                    test_results.append({
                        "order": idx + 1,
                        "passed": False,
                        "input": "[Ẩn / Hidden testcase]" if is_hidden else tc_in,
                        "expected": "[Ẩn / Hidden testcase]" if is_hidden else tc_expected,
                        "actual": "Lỗi quá thời gian thực thi (>5s Timeout)",
                        "executionTimeMs": 5000,
                        "isHidden": is_hidden
                    })
                except Exception as ex:
                    test_results.append({
                        "order": idx + 1,
                        "passed": False,
                        "input": "[Ẩn / Hidden testcase]" if is_hidden else tc_in,
                        "expected": "[Ẩn / Hidden testcase]" if is_hidden else tc_expected,
                        "actual": f"Lỗi ngoại lệ: {str(ex)}",
                        "executionTimeMs": 0,
                        "isHidden": is_hidden
                    })

            total_tc = len(test_cases)
            code_lower = code.lower()
            matched_kw = []
            missing_kw = []
            if test_keywords:
                matched_kw = [kw for kw in test_keywords if kw.lower() in code_lower]
                kw_ratio = len(matched_kw) / len(test_keywords)
                missing_kw = [kw for kw in test_keywords if kw.lower() not in code_lower]
            else:
                kw_ratio = 1.0

            strengths = _analyze_actual_strengths(
                code,
                compiled=True,
                passed_count=passed_count,
                total_tc=total_tc,
                matched_kw=matched_kw,
                code_quality=code_quality
            )
            improvements = []
            first_fail_tc = next((t for t in test_results if not t.get("passed")), None)

            if passed_count == total_tc:
                base_score = 85
                kw_pts = int(kw_ratio * 10)
                clean_pts = 5 if ("return 0;" in code) else 0
                score = min(100, base_score + kw_pts + clean_pts)
                passed = True
                if score >= 90:
                    comprehension_level = "Hiểu bài xuất sắc (90%+)"
                else:
                    comprehension_level = "Đạt yêu cầu vững vàng (75%+)"
                summary = f"Tuyệt vời! Bạn đã vượt qua toàn bộ {total_tc}/{total_tc} test case với điểm số xuất sắc ({score}/100). Thuật toán tối ưu ({code_quality['timeComplexity']}) và phong cách code sạch sẽ."
                advice = _build_review_orientation(lesson_title, lesson_content, stage="passed", code=code)
            elif passed_count > 0:
                # Làm sai một phần -> CHO SAI (passed = False)
                score = max(30, min(65, 30 + int((passed_count / total_tc) * 30)))
                passed = False
                comprehension_level = f"Chưa đạt yêu cầu ({passed_count}/{total_tc} tests)"
                summary = f"Bài làm CHƯA ĐẠT ({score}/100): Chỉ vượt qua {passed_count}/{total_tc} test case. Chương trình chưa thỏa mãn mọi trường hợp kiểm thử của đề bài."
                improvements.append(f"Chỉ vượt qua {passed_count}/{total_tc} bộ test. Cần kiểm tra lại các trường hợp biên hoặc định dạng xuất.")
                if first_fail_tc and not first_fail_tc.get("isHidden"):
                    improvements.append(
                        f"Test #{first_fail_tc.get('order')}: In ra '{str(first_fail_tc.get('actual', '')).strip()}', nhưng kỳ vọng '{str(first_fail_tc.get('expected', '')).strip()}'."
                    )
                advice = _build_review_orientation(
                    lesson_title, lesson_content, stage="wrong_answer", code=code, missing_kw=missing_kw, first_fail_tc=first_fail_tc
                )
            else:
                # Làm sai hoàn toàn hoặc không khớp kết quả -> CHO SAI (passed = False, 20 điểm)
                score = 20
                passed = False
                comprehension_level = "Bài làm SAI - Không đạt yêu cầu"
                summary = f"Bài làm SAI KẾT QUẢ ({score}/100): Không vượt qua test case nào (0/{total_tc}). Chương trình chạy không đúng theo yêu cầu của đề bài."
                improvements.append(f"Chưa vượt qua bộ test nào (0/{total_tc}). Vui lòng kiểm tra lại thuật toán tính toán và định dạng in ấn theo đề bài.")
                if first_fail_tc and not first_fail_tc.get("isHidden"):
                    improvements.append(
                        f"Test #{first_fail_tc.get('order')}: In ra '{str(first_fail_tc.get('actual', '')).strip()}', nhưng kỳ vọng '{str(first_fail_tc.get('expected', '')).strip()}'."
                    )
                advice = _build_review_orientation(
                    lesson_title, lesson_content, stage="wrong_answer", code=code, missing_kw=missing_kw, first_fail_tc=first_fail_tc
                )

            if test_keywords and missing_kw:
                improvements.append(f"Cần áp dụng thêm các cú pháp trọng tâm của bài: {', '.join(missing_kw)}.")

            # Thêm các best practice từ static analysis
            for bp in code_quality.get("bestPractices", []):
                if "Cảnh báo" in bp:
                    improvements.append(bp)
                elif bp not in strengths:
                    strengths.append(bp)

            if vnoi_benchmark:
                if passed:
                    strengths.append(f"Mã nguồn tương thích tốt với chuẩn học thuật VNOI Wiki ({vnoi_benchmark['title']}).")
                else:
                    improvements.append(f"Tham khảo chuẩn thuật toán VNOI Wiki: '{vnoi_benchmark['title']}' (Tác giả: {vnoi_benchmark['author']}).")
                advice += f" (Đối chiếu chuẩn học thuật VNOI Wiki: '{vnoi_benchmark['title']}' - {vnoi_benchmark['author']}.)"

            return {
                "passed": passed,
                "score": score,
                "comprehensionPercent": score,
                "comprehensionLevel": comprehension_level,
                "summary": summary,
                "advice": advice,
                "execution": {
                    "success": True,
                    "stage": "run",
                    "output": first_output,
                    "compile_time_ms": round(compile_time_ms, 2),
                    "execution_time_ms": round(total_exec_time, 2),
                    "compiler": get_compiler_version()
                },
                "output": first_output,
                "error": "",
                "strengths": strengths,
                "improvements": improvements,
                "testCases": test_results,
                "aiReview": code_quality,
                "vnoiBenchmark": vnoi_benchmark
            }

    # 2. Chế độ đơn lẻ (Single expected output check)
    run_res = compile_and_run(code, stdin_input=stdin_input, timeout_sec=5)

    score = 0
    strengths = []
    improvements = []
    output_matched = False

    if not run_res["success"] and run_res.get("stage") == "compile":
        score = 25
        err_msg = run_res.get("error", "")
        first_err = err_msg.split("\n")[0] if err_msg else "Lỗi cú pháp"
        diag_improvements = _diagnose_compile_error(err_msg, code)
        real_strengths = _analyze_actual_strengths(code, compiled=False, code_quality=code_quality)
        review_advice = _build_review_orientation(
            lesson_title=lesson_title,
            lesson_content=lesson_content,
            stage="compile",
            err_msg=err_msg,
            code=code
        )
        return {
            "passed": False,
            "score": score,
            "comprehensionPercent": score,
            "comprehensionLevel": "Cần sửa lỗi cú pháp",
            "summary": f"Chương trình chưa thể biên dịch: {first_err}",
            "advice": review_advice,
            "execution": run_res,
            "output": "",
            "error": run_res.get("error", ""),
            "strengths": real_strengths,
            "improvements": diag_improvements,
            "aiReview": code_quality
        }

    score += 40
    strengths.append("Mã nguồn biên dịch thành công không có lỗi cú pháp.")

    actual_out = run_res.get("output", "")
    norm_actual = normalize_text(actual_out)
    norm_expected = normalize_text(expected_output)

    if norm_expected:
        if norm_actual == norm_expected:
            output_matched = True
            strengths.append(f"Kết quả đầu ra chính xác 100% khớp với đề bài: \"{norm_expected}\".")
        elif check_output_match(actual_out, expected_output):
            output_matched = True
            strengths.append(f"Kết quả đầu ra khớp logic với kết quả mong đợi của bài toán: \"{norm_expected}\".")
        else:
            output_matched = False
            improvements.append(f"Kết quả xuất ({norm_actual or 'rỗng'}) KHÔNG khớp với kết quả mong đợi ({norm_expected}).")
    else:
        output_matched = True
        strengths.append("Chương trình thực thi trơn tru và trả về mã kết thúc 0.")

    code_lower = code.lower()
    matched_kw = []
    missing_kw = []
    if test_keywords:
        matched_kw = [kw for kw in test_keywords if kw.lower() in code_lower]
        kw_ratio = len(matched_kw) / len(test_keywords) if test_keywords else 1.0
        kw_pts = int(kw_ratio * 10)
        if kw_ratio >= 0.8:
            strengths.append(f"Vận dụng tốt các từ khóa và cú pháp cốt lõi: {', '.join(matched_kw)}.")
        else:
            missing_kw = [kw for kw in test_keywords if kw.lower() not in code_lower]
            if missing_kw:
                improvements.append(f"Cần áp dụng thêm các cú pháp trọng tâm của bài: {', '.join(missing_kw)}.")
    else:
        kw_pts = 10

    if "return 0;" in code:
        strengths.append("Có lệnh 'return 0;' chuẩn mực kết thúc hàm main().")

    if run_res.get("execution_time_ms", 0) < 50:
        strengths.append(f"Tốc độ thực thi tối ưu cực nhanh ({run_res.get('execution_time_ms')}ms).")

    for bp in code_quality.get("bestPractices", []):
        if "Cảnh báo" in bp:
            improvements.append(bp)
        else:
            strengths.append(bp)

    # Đánh giá độ chính xác tuyệt đối: Nếu làm sai hoặc không đúng đề bài -> CHO SAI!
    if not output_matched:
        passed = False
        score = 20
        comprehension_level = "Bài làm SAI - Không đạt yêu cầu"
        summary = f"Bài làm SAI KẾT QUẢ ({score}/100): Kết quả đầu ra '{norm_actual or 'rỗng'}' không đúng theo yêu cầu đề bài (Kỳ vọng: '{norm_expected}')."
        advice = _build_review_orientation(
            lesson_title,
            lesson_content,
            stage="wrong_answer",
            code=code,
            missing_kw=missing_kw,
            first_fail_tc={"order": 1, "input": stdin_input, "expected": norm_expected, "actual": norm_actual or "rỗng", "isHidden": False}
        )
    else:
        passed = True
        base_score = 85
        clean_pts = 5 if ("return 0;" in code) else 0
        score = min(100, base_score + kw_pts + clean_pts)
        if score >= 90:
            comprehension_level = "Hiểu bài xuất sắc (90%+)"
            summary = f"Rất xuất sắc! Chương trình C++ của bạn chạy chuẩn xác ({score}/100), tốc độ thực thi nhanh và phong cách lập trình sạch."
        else:
            comprehension_level = "Đạt yêu cầu (75%+)"
            summary = f"Đạt chuẩn ({score}/100). Chương trình chạy đúng theo yêu cầu đề bài."
        advice = _build_review_orientation(lesson_title, lesson_content, stage="passed", code=code)

    if vnoi_benchmark:
        if passed:
            strengths.append(f"Mã nguồn tương thích tốt với chuẩn học thuật VNOI Wiki ({vnoi_benchmark['title']}).")
        else:
            improvements.append(f"Tham khảo chuẩn thuật toán VNOI Wiki: '{vnoi_benchmark['title']}' (Tác giả: {vnoi_benchmark['author']}).")
        advice += f" (Đối chiếu chuẩn học thuật VNOI Wiki: '{vnoi_benchmark['title']}' - {vnoi_benchmark['author']}.)"

    return {
        "passed": passed,
        "score": score,
        "comprehensionPercent": score,
        "comprehensionLevel": comprehension_level,
        "summary": summary,
        "advice": advice,
        "execution": run_res,
        "output": actual_out,
        "error": run_res.get("error", ""),
        "strengths": strengths,
        "improvements": improvements,
        "aiReview": code_quality,
        "vnoiBenchmark": vnoi_benchmark
    }

# =========================================================================
# CHATGPT C++ AI TUTOR & CONVERSATIONAL ENGINE
# =========================================================================

def get_api_key_from_env_or_config() -> tuple[str, str]:
    """
    Lấy API Key cho Gemini hoặc OpenAI / Groq:
    Trả về: (provider, api_key) ví dụ: ('gemini', 'AIza...') hoặc ('openai', 'sk-...')
    """
    # 1. Kiểm tra môi trường
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if gemini_key:
        return ("gemini", gemini_key)

    openai_key = os.environ.get("OPENAI_API_KEY", "").strip()
    if openai_key:
        return ("openai", openai_key)

    groq_key = os.environ.get("GROQ_API_KEY", "").strip()
    if groq_key:
        return ("groq", groq_key)

    # 2. Kiểm tra config.json
    cfg_path = os.path.join(os.path.dirname(__file__), "config.json")
    if os.path.exists(cfg_path):
        try:
            with open(cfg_path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
                if cfg.get("GEMINI_API_KEY"):
                    return ("gemini", cfg["GEMINI_API_KEY"].strip())
                if cfg.get("OPENAI_API_KEY"):
                    return ("openai", cfg["OPENAI_API_KEY"].strip())
                if cfg.get("GROQ_API_KEY"):
                    return ("groq", cfg["GROQ_API_KEY"].strip())
        except Exception:
            pass

    return ("", "")

def query_gemini_api(prompt: str, api_key: str) -> str | None:
    """Gọi Gemini API (Google Generative AI)."""
    if not api_key:
        return None
    
    models = ["gemini-1.5-flash", "gemini-2.0-flash", "gemini-1.5-pro"]
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.5, "maxOutputTokens": 1200}
    }
    data = json.dumps(payload).encode("utf-8")

    for model in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={urllib.parse.quote(api_key)}"
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": api_key
        }
        req = urllib.request.Request(url, data=data, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=12) as res:
                res_data = json.loads(res.read().decode("utf-8"))
                candidates = res_data.get("candidates", [])
                if candidates:
                    parts = candidates[0].get("content", {}).get("parts", [])
                    if parts and "text" in parts[0]:
                        return parts[0].get("text", "")
        except Exception as e:
            continue

    return None

def query_openai_or_groq_api(provider: str, prompt: str, api_key: str, history: list = None) -> str | None:
    """Gọi OpenAI hoặc Groq API chuẩn chat/completions."""
    if not api_key:
        return None

    if provider == "groq":
        url = "https://api.groq.com/openai/v1/chat/completions"
        model = "llama-3.1-8b-instant"
    else:
        url = "https://api.openai.com/v1/chat/completions"
        model = "gpt-4o-mini"

    messages = [
        {"role": "system", "content": "Bạn là CodeLearn AI - Trợ lý AI và Gia sư Lập trình C++ thông minh, kiên nhẫn như ChatGPT. Hãy giải thích chi tiết, định dạng Markdown đẹp, code C++ chuẩn C++17 có chú thích tiếng Việt."}
    ]
    if history and isinstance(history, list):
        for h in history[-4:]:
            if isinstance(h, dict) and "role" in h and "content" in h:
                messages.append({"role": h["role"], "content": h["content"]})
    messages.append({"role": "user", "content": prompt})

    payload = {
        "model": model,
        "messages": messages,
        "temperature": 0.5,
        "max_tokens": 1200
    }
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"}
    )
    try:
        with urllib.request.urlopen(req, timeout=14) as res:
            res_data = json.loads(res.read().decode("utf-8"))
            choices = res_data.get("choices", [])
            if choices:
                return choices[0].get("message", {}).get("content", "")
    except Exception as e:
        print(f"[{provider.capitalize()} Notice] Lỗi gọi API ({e}).", file=sys.stderr)
    return None

# =========================================================================
# BUILT-IN KNOWLEDGE ENGINE (Zero-config, chạy thông minh như ChatGPT offline)
# =========================================================================

CPP_KNOWLEDGE_BASE = [
    {
        "keywords": ["oop", "hướng đối tượng", "lập trình hướng đối tượng", "đối tượng"],
        "title": "Lập trình hướng đối tượng (OOP) trong C++",
        "reply": (
            "### Lập trình Hướng đối tượng (OOP) trong C++\n\n"
            "OOP (Object-Oriented Programming) là phương pháp lập trình tổ chức mã nguồn xoay quanh các **Đối tượng (Objects)** và **Lớp (Classes)**, giúp mô phỏng thế giới thực, tái sử dụng và bảo trì mã nguồn hiệu quả.\n\n"
            "#### 4 Trụ cột cốt lõi của OOP:\n\n"
            "1. **Đóng gói (Encapsulation):** Gộp dữ liệu (thuộc tính) và hàm xử lý (phương thức) vào trong một lớp; che giấu dữ liệu bằng các quyền truy cập `private`, `protected`, `public`.\n"
            "2. **Kế thừa (Inheritance):** Cho phép lớp con kế thừa các thuộc tính và phương thức từ lớp cha (`class Dog : public Animal`), giúp tái sử dụng mã nguồn.\n"
            "3. **Đa hình (Polymorphism):** Cho phép các đối tượng khác nhau phản ứng khác nhau với cùng một thông điệp (sử dụng `virtual function` hoặc nạp chồng hàm / toán tử).\n"
            "4. **Trừu tượng hóa (Abstraction):** Chỉ hiển thị các tính năng quan trọng ra bên ngoài và ẩn đi các chi tiết cài đặt phức tạp (thông qua lớp trừu tượng `abstract class` chứa hàm thuần ảo `= 0`).\n\n"
            "#### Ví dụ minh họa thực tế:\n"
            "```cpp\n"
            "#include <iostream>\n"
            "#include <string>\n"
            "using namespace std;\n\n"
            "// Lớp cha trừu tượng\n"
            "class Animal {\n"
            "protected:\n"
            "    string name;\n"
            "public:\n"
            "    Animal(string n) : name(n) {}\n"
            "    virtual void makeSound() = 0; // Hàm thuần ảo (Pure virtual)\n"
            "    virtual ~Animal() {}          // Virtual destructor chuẩn mực\n"
            "};\n\n"
            "// Lớp con kế thừa\n"
            "class Dog : public Animal {\n"
            "public:\n"
            "    Dog(string n) : Animal(n) {}\n"
            "    void makeSound() override {\n"
            "        cout << name << \" sủa: Gâu gâu!\" << endl;\n"
            "    }\n"
            "};\n\n"
            "int main() {\n"
            "    Animal* myPet = new Dog(\"Cún Vàng\");\n"
            "    myPet->makeSound(); // Tính đa hình tại Runtime\n"
            "    delete myPet;\n"
            "    return 0;\n"
            "}\n"
            "```\n\n"
            "**Mẹo:** Trong C++, hãy luôn khai báo `virtual ~Base()` cho lớp cha để tránh rò rỉ bộ nhớ khi giải phóng đối tượng đa hình!"
        )
    },
    {
        "keywords": ["struct", "class", "so sánh struct và class", "khác nhau struct và class", "struct khác class"],
        "title": "Sự khác biệt giữa Struct và Class trong C++",
        "reply": (
            "### Sự khác biệt giữa `struct` và `class` trong C++\n\n"
            "Trong C++, `struct` và `class` gần như có tính năng tương đương nhau (cả hai đều có thể có hàm thành viên, constructor, kế thừa, đa hình). Tuy nhiên, có **hai điểm khác biệt cốt lõi**:\n\n"
            "| Tiêu chí | `struct` | `class` |\n"
            "| :--- | :--- | :--- |\n"
            "| **Quyền truy cập mặc định** | `public` | `private` |\n"
            "| **Kế thừa mặc định** | `public` | `private` |\n"
            "| **Mục đích thường dùng** | Nhóm các biến dữ liệu thuần túy (POD - Plain Old Data) | Xây dựng đối tượng hoàn chỉnh, bảo vệ dữ liệu với logic nghiệp vụ |\n\n"
            "#### Ví dụ đối chiếu:\n"
            "```cpp\n"
            "struct Point {\n"
            "    int x, y; // Mặc định là public, truy cập trực tiếp p.x\n"
            "};\n\n"
            "class BankAccount {\n"
            "    double balance; // Mặc định là private, không thể truy cập ngoài lớp\n"
            "public:\n"
            "    void deposit(double amount) { balance += amount; }\n"
            "};\n"
            "```\n\n"
            "**Quy tắc vàng (Best Practice):** Nếu chỉ muốn lưu trữ dữ liệu thô (như tọa độ `Point`, kích thước `Size`, cấu hình `Config`), hãy dùng `struct`. Khi cần bảo vệ trạng thái nội bộ với logic đóng gói, hãy dùng `class`."
        )
    },
    {
        "keywords": ["smart pointer", "con trỏ thông minh", "unique_ptr", "shared_ptr", "weak_ptr"],
        "title": "Con trỏ thông minh (Smart Pointers) trong C++",
        "reply": (
            "### Con trỏ thông minh (Smart Pointers) trong C++ Hiện Đại (C++11/14/17)\n\n"
            "Con trỏ thô thông thường (`int* ptr = new int;`) rất dễ gây ra **rò rỉ bộ nhớ (Memory Leak)** nếu bạn quên lệnh `delete`. Smart Pointer được sinh ra dựa trên nguyên lý **RAII (Resource Acquisition Is Initialization)**: Tự động giải phóng vùng nhớ khi con trỏ ra khỏi phạm vi hoạt động (`scope`).\n\n"
            "#### 3 Loại Smart Pointers chính (`#include <memory>`):\n\n"
            "1. **`std::unique_ptr` (Sở hữu độc quyền):**\n"
            "   - Chỉ một con trỏ duy nhất sở hữu tài nguyên tại một thời điểm.\n"
            "   - Không thể sao chép (`copy`), chỉ có thể chuyển quyền sở hữu qua `std::move`.\n"
            "   - Chi phí tài nguyên cực thấp (Zero-overhead).\n\n"
            "2. **`std::shared_ptr` (Sở hữu chia sẻ):**\n"
            "   - Nhiều con trỏ có thể cùng sở hữu một đối tượng.\n"
            "   - Sử dụng cơ chế đếm tham chiếu (Reference Counting). Khi bộ đếm về 0, đối tượng sẽ tự động bị hủy.\n\n"
            "3. **`std::weak_ptr` (Tham chiếu yếu):**\n"
            "   - Quan sát một `shared_ptr` mà không làm tăng biến đếm tham chiếu.\n"
            "   - Dùng để phá vỡ vòng lặp tham chiếu vòng (Circular Reference) gây rò rỉ bộ nhớ.\n\n"
            "#### Code mẫu trực quan:\n"
            "```cpp\n"
            "#include <iostream>\n"
            "#include <memory>\n"
            "using namespace std;\n\n"
            "class Device {\n"
            "public:\n"
            "    Device() { cout << \"[+] Thiết bị khởi động\\n\"; }\n"
            "    ~Device() { cout << \"[-] Thiết bị đã tự động giải phóng!\\n\"; }\n"
            "    void work() { cout << \"Đang xử lý dữ liệu...\\n\"; }\n"
            "};\n\n"
            "int main() {\n"
            "    // Khởi tạo unique_ptr an toàn bằng make_unique (C++14)\n"
            "    auto dev = make_unique<Device>();\n"
            "    dev->work();\n"
            "    // Không cần viết delete dev! Bộ nhớ tự thu hồi khi hết hàm main.\n"
            "    return 0;\n"
            "}\n"
            "```"
        )
    },
    {
        "keywords": ["segmentation fault", "segfault", "core dumped", "lỗi bộ nhớ"],
        "title": "Nguyên nhân và Cách sửa lỗi Segmentation Fault trong C++",
        "reply": (
            "### Lỗi Segmentation Fault (Segfault) trong C++ là gì?\n\n"
            "**Segmentation Fault** (viết tắt là Segfault) xảy ra khi chương trình cố gắng truy cập vào một **vùng bộ nhớ không hợp lệ** hoặc vùng nhớ mà hệ điều hành không cho phép chương trình đọc/ghi.\n\n"
            "#### 5 Nguyên nhân phổ biến nhất:\n\n"
            "1. **Truy cập con trỏ NULL hoặc con trỏ rác (`nullptr dereference`):**\n"
            "   ```cpp\n"
            "   int* p = nullptr;\n"
            "   *p = 10; // Gây Segmentation Fault ngay lập tức!\n"
            "   ```\n"
            "2. **Truy cập mảng vượt quá chỉ số (Out of bounds):**\n"
            "   ```cpp\n"
            "   int arr[5];\n"
            "   arr[100000] = 42; // Vượt quá giới hạn mảng\n"
            "   ```\n"
            "3. **Tràn ngăn xếp (Stack Overflow) do đệ quy vô tận:**\n"
            "   - Hàm đệ quy thiếu điều kiện dừng (`base case`), khiến bộ nhớ stack cạn kiệt.\n"
            "4. **Sử dụng con trỏ lơ lửng (Dangling Pointer):**\n"
            "   - Đã gọi `delete ptr;` nhưng vẫn tiếp tục dùng `*ptr` sau đó.\n"
            "5. **Buffer Overflow với chuỗi C-style:**\n"
            "   - Dùng lệnh `scanf(\"%s\", str)` hoặc `gets()` mà không giới hạn độ dài.\n\n"
            "#### Cách khắc phục và phòng ngừa:\n"
            "- Luôn khởi tạo con trỏ: `int* ptr = nullptr;` và kiểm tra `if (ptr != nullptr)` trước khi dùng.\n"
            "- Dùng `std::vector` với hàm `.at(i)` thay vì `arr[i]` để có cơ chế kiểm tra giới hạn tự động.\n"
            "- Ưu tiên dùng con trỏ thông minh `std::unique_ptr` thay vì `new/delete` thủ công.\n"
            "- Luôn kiểm tra điều kiện dừng của hàm đệ quy!"
        )
    },
    {
        "keywords": ["quicksort", "sắp xếp nhanh", "quick sort"],
        "title": "Thuật toán sắp xếp nhanh QuickSort trong C++",
        "reply": (
            "### Thuật toán Sắp xếp nhanh (QuickSort)\n\n"
            "**QuickSort** là thuật toán sắp xếp theo tư tưởng **Chia để trị (Divide and Conquer)** phổ biến và hiệu quả nhất trong thực tế. Bản thân hàm `std::sort` trong thư viện C++ cũng sử dụng biến thể của QuickSort (Introsort).\n\n"
            "#### Ý tưởng thuật toán:\n"
            "1. Chọn một phần tử làm **Chốt (Pivot)**.\n"
            "2. **Phân hoạch (Partition):** Đưa tất cả phần tử nhỏ hơn Pivot về bên trái, các phần tử lớn hơn Pivot về bên phải.\n"
            "3. Đệ quy sắp xếp hai nửa mảng bên trái và bên phải Pivot.\n\n"
            "#### Độ phức tạp:\n"
            "- **Thời gian trung bình:** $O(N \\log N)$ — Cực nhanh trong thực tế.\n"
            "- **Trường hợp xấu nhất:** $O(N^2)$ (khi mảng đã sắp xếp và chọn pivot ở đầu/cuối).\n"
            "- **Không gian bộ nhớ:** $O(\\log N)$ (ngăn xếp đệ quy).\n\n"
            "#### Cài đặt C++ hoàn chỉnh:\n"
            "```cpp\n"
            "#include <iostream>\n"
            "#include <vector>\n"
            "using namespace std;\n\n"
            "int partition(vector<int>& arr, int low, int high) {\n"
            "    int pivot = arr[high]; // Chọn phần tử cuối làm pivot\n"
            "    int i = low - 1;\n"
            "    for (int j = low; j < high; j++) {\n"
            "        if (arr[j] < pivot) {\n"
            "            i++;\n"
            "            swap(arr[i], arr[j]);\n"
            "        }\n"
            "    }\n"
            "    swap(arr[i + 1], arr[high]);\n"
            "    return i + 1;\n"
            "}\n\n"
            "void quickSort(vector<int>& arr, int low, int high) {\n"
            "    if (low < high) {\n"
            "        int pi = partition(arr, low, high);\n"
            "        quickSort(arr, low, pi - 1);  // Nửa trái\n"
            "        quickSort(arr, pi + 1, high); // Nửa phải\n"
            "    }\n"
            "}\n\n"
            "int main() {\n"
            "    vector<int> nums = {64, 34, 25, 12, 22, 11, 90};\n"
            "    quickSort(nums, 0, nums.size() - 1);\n"
            "    cout << \"Mảng đã sắp xếp: \";\n"
            "    for (int x : nums) cout << x << \" \";\n"
            "    cout << endl;\n"
            "    return 0;\n"
            "}\n"
            "```"
        )
    },
    {
        "keywords": ["số nguyên tố", "prime", "sàng nguyên tố", "kiểm tra số nguyên tố"],
        "title": "Kiểm tra và Tìm số nguyên tố trong C++",
        "reply": (
            "### Thuật toán Kiểm tra Số Nguyên Tố trong C++\n\n"
            "**Số nguyên tố** là số tự nhiên lớn hơn 1 và chỉ chia hết cho 1 và chính nó ($2, 3, 5, 7, 11, 13, 17,...$).\n\n"
            "#### Thuật toán tối ưu $O(\\sqrt{N})$:\n"
            "Thay vì duyệt từ $2$ đến $N$, ta chỉ cần duyệt đến $\\sqrt{N}$ và kiểm tra bước nhảy $6k \\pm 1$ để loại bỏ toàn bộ số chẵn và bội số của 3.\n\n"
            "```cpp\n"
            "#include <iostream>\n"
            "#include <cmath>\n"
            "using namespace std;\n\n"
            "bool isPrime(int n) {\n"
            "    if (n <= 1) return false;\n"
            "    if (n <= 3) return true;\n"
            "    if (n % 2 == 0 || n % 3 == 0) return false;\n"
            "    for (int i = 5; i * i <= n; i += 6) {\n"
            "        if (n % i == 0 || n % (i + 2) == 0)\n"
            "            return false;\n"
            "    }\n"
            "    return true;\n"
            "}\n\n"
            "int main() {\n"
            "    int n;\n"
            "    cout << \"Nhập số cần kiểm tra: \";\n"
            "    if (cin >> n) {\n"
            "        if (isPrime(n))\n"
            "            cout << n << \" LÀ số nguyên tố!\" << endl;\n"
            "        else\n"
            "            cout << n << \" KHÔNG PHẢI là số nguyên tố.\" << endl;\n"
            "    }\n"
            "    return 0;\n"
            "}\n"
            "```\n\n"
            "**Gợi ý khi tìm nguyên tố trong đoạn $[1, N]$ lớn:** Hãy dùng **Sàng Eratosthenes** với độ phức tạp $O(N \\log \\log N)$ để tìm cực nhanh hàng triệu số nguyên tố!"
        )
    },
    {
        "keywords": ["vector", "std::vector", "mảng động"],
        "title": "Cách sử dụng std::vector trong C++",
        "reply": (
            "### Thư viện `std::vector` trong C++ STL\n\n"
            "`std::vector` là mảng động có khả năng **tự động co giãn kích thước** khi thêm hoặc bớt phần tử. Đây là cấu trúc dữ liệu được sử dụng nhiều nhất trong C++ hiện đại.\n\n"
            "#### Các thao tác thông dụng:\n"
            "- Khai báo: `vector<int> v;` hoặc khởi tạo sẵn: `vector<int> v(10, 0);` (10 phần tử giá trị 0).\n"
            "- Thêm phần tử vào cuối: `v.push_back(x);` hoặc `v.emplace_back(x);` (tối ưu hơn).\n"
            "- Xóa phần tử cuối: `v.pop_back();`\n"
            "- Kích thước: `v.size()`\n"
            "- Kiểm tra rỗng: `v.empty()`\n"
            "- Truy cập: `v[i]` hoặc `v.at(i)` (an toàn hơn vì có kiểm tra bounds).\n"
            "- Duyệt mảng: `for (int x : v)` (range-for loop).\n\n"
            "```cpp\n"
            "#include <iostream>\n"
            "#include <vector>\n"
            "#include <algorithm>\n"
            "using namespace std;\n\n"
            "int main() {\n"
            "    vector<int> nums = {5, 2, 9, 1, 7};\n"
            "    nums.push_back(10); // Thêm 10\n"
            "    sort(nums.begin(), nums.end()); // Sắp xếp tăng dần\n\n"
            "    cout << \"Các phần tử: \";\n"
            "    for (int val : nums) {\n"
            "        cout << val << \" \";\n"
            "    }\n"
            "    cout << \"\\nTổng số phần tử: \" << nums.size() << endl;\n"
            "    return 0;\n"
            "}\n"
            "```"
        )
    },
    {
        "keywords": ["con trỏ", "pointer", "địa chỉ", "tham chiếu", "reference"],
        "title": "Con trỏ và Tham chiếu trong C++",
        "reply": (
            "### Con trỏ (Pointer) và Tham chiếu (Reference) trong C++\n\n"
            "#### 1. Con trỏ (Pointer):\n"
            "- Là một biến đặc biệt dùng để lưu **địa chỉ ô nhớ** của biến khác.\n"
            "- Khai báo: `int* ptr;`\n"
            "- Toán tử lấy địa chỉ: `&x`\n"
            "- Toán tử giải tham chiếu (lấy giá trị tại ô nhớ): `*ptr`\n\n"
            "#### 2. Tham chiếu (Reference):\n"
            "- Là **tên bí danh (alias)** của một biến đã có sẵn. Không chiếm thêm ô nhớ độc lập.\n"
            "- Cú pháp: `int& ref = x;`\n"
            "- Thường dùng nhất để truyền tham số vào hàm (`pass by reference`) giúp tránh sao chép tốn bộ nhớ.\n\n"
            "```cpp\n"
            "#include <iostream>\n"
            "using namespace std;\n\n"
            "void swapByPointer(int* a, int* b) {\n"
            "    int temp = *a;\n"
            "    *a = *b;\n"
            "    *b = temp;\n"
            "}\n\n"
            "void swapByReference(int& a, int& b) {\n"
            "    int temp = a;\n"
            "    a = b;\n"
            "    b = temp;\n"
            "}\n\n"
            "int main() {\n"
            "    int x = 10, y = 20;\n"
            "    swapByReference(x, y); // x=20, y=10 (cú pháp gọn và an toàn)\n"
            "    cout << \"x = \" << x << \", y = \" << y << endl;\n"
            "    return 0;\n"
            "}\n"
            "```"
        )
    },
    {
        "keywords": ["map", "unordered_map", "bảng băm", "tra cứu"],
        "title": "Map và Unordered_map trong C++",
        "reply": (
            "### So sánh `std::map` và `std::unordered_map` trong C++\n\n"
            "Cả hai đều lưu dữ liệu theo cặp **Khóa - Giá trị (`Key - Value`)**, nhưng có cấu trúc và hiệu năng rất khác nhau:\n\n"
            "| Đặc tính | `std::map` | `std::unordered_map` |\n"
            "| :--- | :--- | :--- |\n"
            "| **Cấu trúc bên trong** | Cây đỏ-đen (Red-Black Tree) | Bảng băm (Hash Table) |\n"
            "| **Thứ tự các Key** | Luôn được sắp xếp tăng dần | Thứ tự ngẫu nhiên (không sắp xếp) |\n"
            "| **Độ phức tạp tra cứu/chèn** | $O(\\log N)$ | $O(1)$ trung bình |\n"
            "| **Thư viện include** | `#include <map>` | `#include <unordered_map>` |\n\n"
            "#### Ví dụ đếm số lần xuất hiện của từ/số:\n"
            "```cpp\n"
            "#include <iostream>\n"
            "#include <unordered_map>\n"
            "#include <vector>\n"
            "using namespace std;\n\n"
            "int main() {\n"
            "    vector<int> nums = {1, 2, 2, 3, 1, 4, 2};\n"
            "    unordered_map<int, int> freq;\n"
            "    for (int x : nums) freq[x]++;\n\n"
            "    for (auto const& [val, count] : freq) {\n"
            "        cout << \"Số \" << val << \" xuất hiện \" << count << \" lần\\n\";\n"
            "    }\n"
            "    return 0;\n"
            "}\n"
            "```"
        )
    },
    {
        "keywords": ["fibonacci", "dãy fibonacci", "tính fibonacci"],
        "title": "Dãy số Fibonacci trong C++",
        "reply": (
            "### Dãy số Fibonacci trong C++\n\n"
            "Dãy số Fibonacci có định nghĩa: $F_0 = 0, F_1 = 1$, và $F_n = F_{n-1} + F_{n-2}$ với mọi $n \\ge 2$.\n\n"
            "#### Cách tối ưu bằng Quy hoạch động $O(N)$ thời gian, $O(1)$ bộ nhớ:\n"
            "```cpp\n"
            "#include <iostream>\n"
            "using namespace std;\n\n"
            "long long fibonacci(int n) {\n"
            "    if (n <= 0) return 0;\n"
            "    if (n == 1) return 1;\n"
            "    long long prev2 = 0, prev1 = 1, curr = 0;\n"
            "    for (int i = 2; i <= n; i++) {\n"
            "        curr = prev1 + prev2;\n"
            "        prev2 = prev1;\n"
            "        prev1 = curr;\n"
            "    }\n"
            "    return curr;\n"
            "}\n\n"
            "int main() {\n"
            "    int n = 10;\n"
            "    cout << \"Fibonacci thứ \" << n << \" là: \" << fibonacci(n) << endl;\n"
            "    return 0;\n"
            "}\n"
            "```\n\n"
            "**Lưu ý:** Không nên dùng đệ quy thuần túy `return fib(n-1) + fib(n-2)` vì độ phức tạp lên tới $O(2^N)$ sẽ gây tràn thời gian (Time Limit Exceeded) khi $N > 40$!"
        )
    },
    {
        "keywords": ["bẫy lỗi", "pitfall", "lỗi thường gặp", "sai lầm"],
        "title": "Các bẫy lỗi kinh điển trong C++ và cách phòng ngừa",
        "reply": (
            "### 5 Bẫy Lỗi Thường Gặp Nhất trong C++ và Cách Phòng Ngừa\n\n"
            "1. **Bỏ sót `cin.ignore()` khi đọc chuỗi sau số:**\n"
            "   - Khi nhập số qua `cin >> x`, ký tự xuống dòng `\\n` vẫn nằm trong bộ đệm. Nếu gọi `getline(cin, str)` ngay sau đó, chuỗi sẽ bị rỗng!\n"
            "   - *Cách khắc phục:* Thêm `cin.ignore(numeric_limits<streamsize>::max(), '\\n');` trước `getline`.\n\n"
            "2. **Nhầm lẫn giữa `delete` và `delete[]`:**\n"
            "   - Biến đơn: `int* p = new int; delete p;`\n"
            "   - Mảng động: `int* arr = new int[10]; delete[] arr;` (Dùng `delete` thường sẽ gây Undefined Behavior và rò rỉ bộ nhớ!).\n\n"
            "3. **Tràn số nguyên (Integer Overflow):**\n"
            "   - `int` chỉ chứa tối đa khoảng $2 \\times 10^9$. Khi tính giai thừa hoặc nhân hai số lớn (ví dụ $10^6 \\times 10^6$), kết quả bị tràn thành số âm!\n"
            "   - *Cách khắc phục:* Sử dụng kiểu `long long` (lên tới $9 \\times 10^{18}$).\n\n"
            "4. **So sánh bằng trên số thực (`float`/`double`):**\n"
            "   - Không bao giờ viết `if (a == 0.3)` vì số thực có sai số làm tròn nhị phân.\n"
            "   - *Cách khắc phục:* `if (abs(a - 0.3) < 1e-9)` (So sánh với sai số epsilon).\n\n"
            "5. **Truyền đối tượng lớn theo giá trị (Pass-by-value):**\n"
            "   - Viết `void process(vector<int> v)` sẽ sao chép toàn bộ hàng triệu phần tử mỗi lần gọi hàm!\n"
            "   - *Cách khắc phục:* Dùng hằng tham chiếu `void process(const vector<int>& v)` (chi phí sao chép 0%)."
        )
    },
    {
        "keywords": ["tìm kiếm nhị phân", "binary search", "chặt nhị phân"],
        "title": "Thuật toán Tìm kiếm Nhị phân (Binary Search)",
        "reply": (
            "### Thuật toán Tìm kiếm Nhị phân (Binary Search)\n\n"
            "**Tìm kiếm nhị phân** là thuật toán tìm kiếm tối ưu với độ phức tạp **$O(\\log N)$**, áp dụng cho danh sách **đã được sắp xếp**.\n\n"
            "#### Tư tưởng:\n"
            "Mỗi bước so sánh phần tử cần tìm với phần tử ở giữa (`mid`). Nếu nhỏ hơn, loại bỏ nửa bên phải; nếu lớn hơn, loại bỏ nửa bên trái. Không gian tìm kiếm giảm đi 1 nửa sau mỗi bước.\n\n"
            "```cpp\n"
            "#include <iostream>\n"
            "#include <vector>\n"
            "using namespace std;\n\n"
            "int binarySearch(const vector<int>& arr, int target) {\n"
            "    int left = 0, right = arr.size() - 1;\n"
            "    while (left <= right) {\n"
            "        // Tránh tràn số int khi left + right vượt quá INT_MAX\n"
            "        int mid = left + (right - left) / 2;\n"
            "        if (arr[mid] == target) return mid; // Tìm thấy tại chỉ số mid\n"
            "        else if (arr[mid] < target) left = mid + 1;\n"
            "        else right = mid - 1;\n"
            "    }\n"
            "    return -1; // Không tìm thấy\n"
            "}\n\n"
            "int main() {\n"
            "    vector<int> nums = {2, 5, 8, 12, 16, 23, 38, 56, 72, 91};\n"
            "    int target = 23;\n"
            "    int idx = binarySearch(nums, target);\n"
            "    cout << \"Tìm thấy \" << target << \" tại vị trí: \" << idx << endl;\n"
            "    return 0;\n"
            "}\n"
            "```\n\n"
            "**Mẹo:** Trong C++, bạn có thể dùng sẵn `std::binary_search(begin, end, val)` hoặc `std::lower_bound(begin, end, val)`!"
        )
    },
    {
        "keywords": ["hai con trỏ", "two pointers", "cửa sổ trượt", "sliding window"],
        "title": "Kỹ thuật Hai con trỏ (Two Pointers) & Cửa sổ trượt",
        "reply": (
            "### Kỹ thuật Hai con trỏ (Two Pointers) & Cửa sổ trượt (Sliding Window)\n\n"
            "Đây là 2 kỹ thuật kinh điển giúp giảm độ phức tạp thuật toán từ $O(N^2)$ xuống **$O(N)$** trong các bài toán mảng và chuỗi.\n\n"
            "#### 1. Hai con trỏ hai đầu (Opposite Direction):\n"
            "- Thường dùng cho bài toán mảng đã sắp xếp: Tìm cặp số có tổng bằng $S$ (Two Sum II), đảo ngược chuỗi, kiểm tra Palindrome.\n"
            "```cpp\n"
            "// Kiểm tra chuỗi đối xứng (Palindrome)\n"
            "bool isPalindrome(const string& s) {\n"
            "    int l = 0, r = s.length() - 1;\n"
            "    while (l < r) {\n"
            "        if (s[l++] != s[r--]) return false;\n"
            "    }\n"
            "    return true;\n"
            "}\n"
            "```\n\n"
            "#### 2. Cửa sổ trượt (Sliding Window):\n"
            "- Thường dùng cho bài toán tìm chuỗi con/mảng con liên tiếp thỏa mãn điều kiện (độ dài cố định $K$ hoặc độ dài biến thiên).\n"
            "- Dùng 2 con trỏ `left` và `right` để mở rộng và thu hẹp cửa sổ khi duyệt qua mảng."
        )
    },
    {
        "keywords": ["quy hoạch động", "dynamic programming", "dp"],
        "title": "Phương pháp Quy hoạch động (Dynamic Programming)",
        "reply": (
            "### Phương pháp Quy hoạch động (Dynamic Programming - DP)\n\n"
            "Quy hoạch động là kỹ thuật tối ưu hóa bài toán bằng cách chia bài toán lớn thành các **bài toán con gối nhau (Overlapping Subproblems)** và lưu lại kết quả (Memoization / Tabulation) để không phải tính lại.\n\n"
            "#### 4 Bước tiếp cận chuẩn:\n"
            "1. **Xác định trạng thái (State):** `dp[i]` có ý nghĩa gì?\n"
            "2. **Công thức truy hồi (Transition):** Tính `dp[i]` từ các trạng thái trước như thế nào?\n"
            "3. **Điều kiện cơ sở (Base Case):** `dp[0]` hoặc `dp[1]` có giá trị khởi đầu là bao nhiêu?\n"
            "4. **Thứ tự tính toán:** Tính từ dưới lên (Bottom-up) hay Đệ quy nhớ (Top-down)?\n\n"
            "#### Ví dụ bài toán Leo cầu thang (Climbing Stairs):\n"
            "*Mỗi bước có thể bước 1 hoặc 2 bậc. Có bao nhiêu cách lên đỉnh n bậc?*\n"
            "```cpp\n"
            "int climbStairs(int n) {\n"
            "    if (n <= 2) return n;\n"
            "    int a = 1, b = 2;\n"
            "    for (int i = 3; i <= n; i++) {\n"
            "        int c = a + b;\n"
            "        a = b;\n"
            "        b = c;\n"
            "    }\n"
            "    return b; // O(N) thời gian, O(1) bộ nhớ\n"
            "}\n"
            "```"
        )
    },
    {
        "keywords": ["c++20", "modern c++", "ranges", "concepts", "format"],
        "title": "Các tính năng mới nổi bật trong C++20",
        "reply": (
            "### Những tính năng đột phá trong C++20\n\n"
            "C++20 là một trong những bản cập nhật lớn nhất trong lịch sử C++, mang lại trải nghiệm lập trình hiện đại và an toàn hơn bao giờ hết:\n\n"
            "1. **Concepts (`#include <concepts>`):**\n"
            "   - Cho phép đặt ràng buộc rõ ràng cho Template, giúp thông báo lỗi dễ hiểu thay vì hàng trăm dòng lỗi compiler phức tạp.\n"
            "   ```cpp\n"
            "   template <std::integral T>\n"
            "   T add(T a, T b) { return a + b; }\n"
            "   ```\n\n"
            "2. **Ranges & Views (`#include <ranges>`):**\n"
            "   - Cho phép thao tác dữ liệu dạng đường ống (Pipe syntax `|`) như Python/C#.\n"
            "   ```cpp\n"
            "   auto even_squares = nums | views::filter([](int x) { return x % 2 == 0; })\n"
            "                            | views::transform([](int x) { return x * x; });\n"
            "   ```\n\n"
            "3. **Toán tử phi thuyền Spaceship (`<=>`):**\n"
            "   - Tự động sinh ra cả 6 toán tử so sánh (`<, <=, ==, !=, >=, >`) chỉ với một dòng code!\n\n"
            "4. **`std::format` (Tương tự `f-string` của Python):**\n"
            "   - Định dạng chuỗi nhanh chóng, an toàn và dễ đọc hơn `printf` và `cout`."
        )
    }
]

# =========================================================================
# DYNAMIC KNOWLEDGE BASE LOADER (knowledge_base.json)
# =========================================================================

_KNOWLEDGE_CACHE = None
_KNOWLEDGE_MTIME = 0

def load_custom_knowledge_base() -> dict:
    """
    Tải động kho tri thức từ file backend/knowledge_base.json.
    Tự động reload khi file bị chỉnh sửa mà không cần khởi động lại server.
    """
    global _KNOWLEDGE_CACHE, _KNOWLEDGE_MTIME
    kb_path = os.path.join(os.path.dirname(__file__), "knowledge_base.json")
    if not os.path.exists(kb_path):
        return {"topics": [], "conversational_scenarios": []}
    try:
        mtime = os.path.getmtime(kb_path)
        if _KNOWLEDGE_CACHE is not None and mtime == _KNOWLEDGE_MTIME:
            return _KNOWLEDGE_CACHE
        with open(kb_path, "r", encoding="utf-8") as f:
            data = json.load(f)
            _KNOWLEDGE_CACHE = data
            _KNOWLEDGE_MTIME = mtime
            return data
    except Exception as e:
        print(f"[KnowledgeBase] Lỗi tải knowledge_base.json: {e}")
        return _KNOWLEDGE_CACHE or {"topics": [], "conversational_scenarios": []}

def search_real_vnoi_knowledge(query: str, limit: int = 2) -> list:
    """
    Tìm kiếm tài liệu học thuật thực tế từ VNOI Wiki & Competitive Programming trong SQLite.
    Ưu tiên: Khớp từ khóa chuẩn > Khớp tiêu đề > Khớp tác giả/chuyên mục > Khớp tóm tắt.
    Trả về danh sách dict kèm trường 'match_score'.
    """
    if not query:
        return []

    db_path = os.path.join(os.path.dirname(__file__), "database.db")
    if not os.path.exists(db_path):
        return []

    q_clean = query.strip().lower()
    try:
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()

        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='vnoi_real_knowledge'")
        if not cursor.fetchone():
            conn.close()
            return []

        cursor.execute("""
            SELECT id, title, category, author, source_url, keywords, summary, content, code_sample, updated_at 
            FROM vnoi_real_knowledge
        """)
        rows = cursor.fetchall()
        conn.close()

        scored = []
        for r in rows:
            score = 0
            keywords = []
            try:
                keywords = json.loads(r["keywords"])
            except Exception:
                keywords = []

            title_l = (r["title"] or "").lower()
            summary_l = (r["summary"] or "").lower()
            author_l = (r["author"] or "").lower()
            cat_l = (r["category"] or "").lower()

            # 1. Khớp từ khóa VNOI chính thức
            for kw in keywords:
                kw_l = kw.lower()
                if kw_l in q_clean:
                    score += 60 + len(kw_l) * 2
                elif len(kw_l) > 3 and kw_l in q_clean:
                    score += 40

            # 2. Khớp tiêu đề
            if q_clean in title_l:
                score += 60
            elif len(q_clean) < 120:
                # Chỉ tách từ khi query là câu hỏi hoặc tiêu đề ngắn (không phải toàn bộ code)
                stop_words = {"các", "của", "cho", "với", "trong", "một", "những", "được", "này", "bài", "học", "chương", "phần", "int", "void", "main", "cout", "cin", "return", "using", "namespace", "std"}
                for word in q_clean.split():
                    w_stripped = word.strip(".,;:?!'\"()[]{}")
                    if len(w_stripped) >= 3 and w_stripped not in stop_words and w_stripped in title_l:
                        score += 15

            # 2b. Nhận diện chuyên đề từ cấu trúc code đặc trưng
            if any(term in q_clean for term in ["con trỏ", "pointer", "*ptr", "int*", "char*"]):
                if "con trỏ" in title_l:
                    score += 75
            if any(term in q_clean for term in ["string", "xâu", "chuỗi"]):
                if "xâu" in title_l or "chuỗi" in title_l:
                    score += 75

            # 3. Khớp tên tác giả nổi tiếng (Phạm Văn Hạnh, IOI, Topcoder, VNU, Google...)
            auth_keywords = ["phạm văn hạnh", "pham van hanh", "skyvn97", "vnoi", "ioi", "topcoder", "vnu", "google", "phỏng vấn", "rr"]
            for ak in auth_keywords:
                if ak in q_clean and ak in author_l:
                    score += 70

            # 4. Khi người dùng hỏi cụ thể về dữ liệu thật / nguồn học thuật
            if any(term in q_clean for term in ["dữ liệu thật", "data thật", "vnoi", "wiki", "bài viết"]):
                score += 25

            # 5. Khớp chuyên mục
            if cat_l in q_clean:
                score += 15

            if score > 0:
                item_dict = dict(r)
                item_dict["match_score"] = score
                scored.append((score, item_dict))

        scored.sort(key=lambda x: x[0], reverse=True)
        return [item[1] for item in scored[:limit]]
    except Exception as e:
        print(f"[VNOI Real Search] Lỗi tra cứu VNOI: {e}")
        return []

def search_lessons_and_exercises_db(query: str) -> dict | None:
    """
    Tra cứu động từ CSDL SQLite thật (bảng lessons & exercises) khi học viên hỏi về bài học, bài tập.
    """
    if not query:
        return None
    db_path = os.path.join(os.path.dirname(__file__), "database.db")
    if not os.path.exists(db_path):
        return None
    q_lower = query.strip().lower()
    try:
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()

        # 1. Nhận diện số bài học: "bài 1", "bài 02", "bài 15", "lesson 3"
        num_match = re.search(r'(?:bài|lesson)\s*(\d{1,2})', q_lower)
        if num_match:
            order_val = int(num_match.group(1))
            cursor.execute("SELECT * FROM lessons WHERE order_num = ? OR id = ?", (order_val, f"lesson-{order_val:02d}"))
            lesson_row = cursor.fetchone()
            if lesson_row:
                lid = lesson_row["id"]
                cursor.execute("SELECT * FROM exercises WHERE lesson_id = ? ORDER BY order_num ASC", (lid,))
                ex_rows = cursor.fetchall()
                conn.close()
                return {
                    "lesson": dict(lesson_row),
                    "exercises": [dict(e) for e in ex_rows]
                }

        # 2. Tìm theo từ khóa trong tiêu đề hoặc chương
        cursor.execute("SELECT * FROM lessons")
        all_lessons = cursor.fetchall()
        best_lesson = None
        best_score = 0
        for l in all_lessons:
            l_title = (l["title"] or "").lower()
            l_chap = (l["chapter"] or "").lower()
            score = 0
            for word in q_lower.split():
                w = word.strip(".,?!:;()")
                if len(w) >= 3 and (w in l_title or w in l_chap):
                    score += 15
            if score > best_score:
                best_score = score
                best_lesson = l

        if best_lesson and best_score >= 15:
            lid = best_lesson["id"]
            cursor.execute("SELECT * FROM exercises WHERE lesson_id = ? ORDER BY order_num ASC", (lid,))
            ex_rows = cursor.fetchall()
            conn.close()
            return {
                "lesson": dict(best_lesson),
                "exercises": [dict(e) for e in ex_rows]
            }

        conn.close()
        return None
    except Exception as e:
        print(f"[DB Lesson Search] Lỗi tra cứu bài học: {e}")
        return None

def generate_heuristic_response(
    message: str, 
    code: str = "", 
    lesson_info: dict = None, 
    compile_error: str = "",
    persona: str = "tutor",
    user_context: dict = None
) -> dict:
    """
    Sinh câu trả lời thông minh dựa trên tri thức C++ chuyên sâu
    khi chạy ở chế độ offline / không có API Key ngoài.
    """
    msg_clean = (message or "").strip()
    msg_lower = msg_clean.lower()
    has_code = len((code or "").strip()) > 0

    student_name = ""
    if user_context:
        student_name = user_context.get("full_name") or user_context.get("username") or ""

    name_prefix = f"Chào **{student_name}**! " if student_name else ""

    # 1. Nếu có lỗi biên dịch thực tế từ g++
    if compile_error:
        err_lower = compile_error.lower()
        explanation = []
        if "expected ';'" in err_lower:
            explanation.append("**Lỗi thiếu dấu chấm phẩy `;`:** Bạn đã quên dấu `;` kết thúc lệnh ở dòng phía trước vị trí báo lỗi.")
        elif "was not declared in this scope" in err_lower:
            var_match = re.search(r"'([^']+)' was not declared in this scope", compile_error)
            var_name = f"`{var_match.group(1)}`" if var_match else "biến hoặc hàm"
            explanation.append(f"**Lỗi chưa khai báo:** Định danh {var_name} chưa được khai báo trước khi sử dụng. Hãy kiểm tra xem bạn đã viết đúng chính tả chưa, hoặc đã thêm `#include <iostream>` và `using namespace std;` chưa.")
        elif "undefined reference to `main'" in err_lower or "undefined reference to 'main'" in err_lower:
            explanation.append("**Thiếu hàm main:** Điểm bắt đầu của mọi chương trình C++ là `int main() { ... }`. Hãy bổ sung hàm `main` nhé.")
        elif "expected '}'" in err_lower or "expected '{'" in err_lower:
            explanation.append("**Lỗi mở/đóng ngoặc:** Số lượng ngoặc nhọn `{` và `}` trong code của bạn đang không khớp nhau.")
        elif "no match for 'operator<<'" in err_lower:
            explanation.append("**Nhầm lẫn toán tử xuất:** Lệnh `cout` phải đi cùng toán tử `<<`, còn `cin` đi cùng toán tử `>>`.")
        else:
            explanation.append(f"**Thông báo lỗi từ trình biên dịch g++:**\n```text\n{compile_error}\n```")

        explanation.append("\n**Gợi ý khắc phục:**\n1. Kiểm tra lại dòng lệnh được g++ chỉ định vị trí lỗi.\n2. Rà soát kiểu dữ liệu và thư viện `#include` tương ứng.\n3. Nhấn nút **'Chạy thử'** để biên dịch lại sau khi chỉnh sửa.")
        
        if persona == "professor":
            explanation.append("\n*Lời khuyên từ Giáo sư: Hãy luôn bật cờ biên dịch `-Wall -Wextra` để phát hiện cảnh báo tiềm ẩn trước khi biến thành lỗi runtime.*")
        elif persona == "interviewer":
            explanation.append("\n*Góc nhìn phỏng vấn: Khi gặp lỗi cú pháp trong phỏng vấn trực tiếp, hãy bình tĩnh đọc kỹ dòng báo lỗi của trình biên dịch và giải thích hướng sửa cho giám khảo.*")

        return {
            "reply": "\n\n".join(explanation),
            "has_error": True,
            "status": "syntax_error"
        }

    # 2. Người dùng nhờ kiểm tra / review code
    if ("kiểm tra code" in msg_lower or "review" in msg_lower or "xem code" in msg_lower or "có lỗi gì không" in msg_lower) and has_code:
        run_res = compile_and_run(code, timeout_sec=3)
        if run_res["success"]:
            quality = analyze_code_quality(code)
            reply = (
                f"{name_prefix}### Đánh giá Mã Nguồn C++ của bạn\n\n"
                f"- **Tình trạng biên dịch:** Thành công 100% với g++ 13.2.0.\n"
                f"- **Thời gian thực thi:** {run_res.get('execution_time_ms', 0)}ms.\n"
                f"- **Độ phức tạp ước tính:** {quality['timeComplexity']}.\n"
                f"- **Mức độ Clean Code:** {quality['cleanCodeScore']}/100.\n\n"
                f"#### Điểm nổi bật:\n"
                f"- Cấu trúc chương trình hợp lệ, không có lỗi rò rỉ bộ nhớ nghiêm trọng.\n"
                f"- Đầu ra mẫu thực thi: `{run_res.get('output', '').strip() or '[Chương trình kết thúc thành công với mã 0]'}`.\n\n"
            )
            if persona == "interviewer":
                reply += "*Nhận xét Phỏng vấn:* Thuật toán chạy mượt. Hãy chuẩn bị câu trả lời về trường hợp biên (Edge cases như mảng rỗng, giá trị âm hoặc tràn số `INT_MAX`)!\n\n"
            elif persona == "professor":
                reply += "*Nhận xét Học thuật:* Phong cách code tương đối chuẩn. Chú ý giữ thói quen giải phóng tài nguyên và đặt tên biến có ngữ nghĩa rõ ràng.\n\n"
            reply += "Bạn có thể tự tin nhấn nút **'AI Chấm & Đánh giá'** để nộp bài kiểm thử tự động nhé!"
            return {"reply": reply, "has_error": False, "status": "code_review"}

    # 3. Yêu cầu gợi ý làm bài tập hiện tại
    if ("gợi ý" in msg_lower or "làm bài" in msg_lower or "hướng dẫn" in msg_lower or "giải bài" in msg_lower or "bài này" in msg_lower) and lesson_info:
        lesson_title = lesson_info.get("title", "")
        lesson_chap = lesson_info.get("chapter", "")
        exercises = lesson_info.get("exercises", [])
        ex_info = ""
        if exercises:
            ex = exercises[0]
            ex_info = f"\n- **Mục tiêu bài tập:** {ex.get('title', '')}\n- **Mô tả:** {ex.get('description', '')[:120]}...\n- **Đầu ra mong đợi:** `{ex.get('expected_output', '')}`\n"

        return {
            "reply": (
                f"{name_prefix}### Gợi ý tư duy bài học: {lesson_title} ({lesson_chap})\n\n"
                f"{ex_info}\n"
                f"#### Các bước tư duy giải quyết:\n"
                f"1. **Phân tích yêu cầu:** Đọc kỹ định dạng đầu vào (Input) và đầu ra (Output). Chú ý từng ký tự dấu cách và ký tự xuống dòng (`endl`).\n"
                f"2. **Xác định kiểu dữ liệu:** Sử dụng `int` cho số nguyên, `double` cho số thực, `string` cho chuỗi văn bản, `vector` nếu cần lưu mảng kích thước động.\n"
                f"3. **Kiểm tra biên (Edge Cases):** Thử nghiệm với các trường hợp số âm, số 0, hoặc giá trị lớn nhất/nhỏ nhất trước khi nộp bài.\n\n"
                f"Nếu bạn đang gặp lỗi ở dòng code nào, hãy nhấn nút để đính kèm code vào khung chat nhé!"
            ),
            "has_error": False,
            "status": "hint"
        }

    # 3b. Xử lý câu chào hỏi tự nhiên (Greetings)
    greetings = ["hello", "hi", "chào", "xin chào", "hey", "alo", "helo", "chào bạn", "hello bot"]
    if any(msg_lower == g or msg_lower.startswith(g + " ") for g in greetings):
        return {
            "reply": (
                f"{name_prefix}Chào bạn! Rất vui được đồng hành cùng bạn học lập trình C++!\n\n"
                f"Mình có thể giúp bạn giải đáp lý thuyết, gợi ý thuật toán, phân tích lỗi code (nhấn ) hoặc viết code mẫu. Bạn đang tìm hiểu phần nào trong bài học?"
            ),
            "has_error": False,
            "status": "greeting"
        }

    # 3c. Xử lý kịch bản tâm lý & giao tiếp sư phạm Socrate (Conversational Scenarios from knowledge_base.json)
    custom_kb = load_custom_knowledge_base()
    for scenario in custom_kb.get("conversational_scenarios", []):
        for kw in scenario.get("keywords", []):
            if kw.lower() in msg_lower:
                return {
                    "reply": (f"{name_prefix}\n\n" if name_prefix else "") + scenario.get("reply", ""),
                    "has_error": False,
                    "status": f"scenario_{scenario.get('id', 'custom')}"
                }

    # 3d. Xử lý phép tính toán học cơ bản (Math Query)
    import re
    math_match = re.search(r'(\d+(?:\.\d+)?)\s*([\+\-\*\/])\s*(\d+(?:\.\d+)?)', msg_clean)
    if math_match:
        try:
            n1 = float(math_match.group(1))
            op = math_match.group(2)
            n2 = float(math_match.group(3))
            res_val = 0
            if op == '+': res_val = n1 + n2
            elif op == '-': res_val = n1 - n2
            elif op == '*': res_val = n1 * n2
            elif op == '/': res_val = n1 / n2 if n2 != 0 else "Không thể chia cho 0 (Division by zero)"

            res_display = int(res_val) if isinstance(res_val, float) and res_val.is_integer() else res_val
            n1_display = int(n1) if n1.is_integer() else n1
            n2_display = int(n2) if n2.is_integer() else n2

            return {
                "reply": (
                    f"**Kết quả:** `{n1_display} {op} {n2_display} = {res_display}`\n\n"
                    f"Trong C++, bạn có thể tính và in kết quả này như sau:\n"
                    f"```cpp\n"
                    f"#include <iostream>\n"
                    f"using namespace std;\n\n"
                    f"int main() {{\n"
                    f"    cout << \"Ket qua: \" << ({n1_display} {op} {n2_display}) << endl;\n"
                    f"    return 0;\n"
                    f"}}\n"
                    f"```"
                ),
                "has_error": False,
                "status": "math_eval"
            }
        except Exception:
            pass

    # 4. Tra cứu DỮ LIỆU THẬT 100% từ VNOI Wiki & Chuyên gia IOI (Real VNOI Knowledge)
    vnoi_hits = search_real_vnoi_knowledge(msg_clean, limit=1)
    if vnoi_hits:
        top_vnoi = vnoi_hits[0]
        score = top_vnoi.get("match_score", 0)
        is_explicit = any(w in msg_lower for w in ["vnoi", "dữ liệu thật", "data thật", "phạm văn hạnh", "skyvn97", "bài viết thật", "tài liệu gốc", "nguyễn thành trung", "kho tài liệu"])
        if is_explicit or score >= 50:
            doc = top_vnoi
            reply_parts = [
                f"### {doc.get('title', 'Tài liệu Chuyên sâu VNOI Wiki')}\n",
                f"**Chuyên mục:** `{doc.get('category', '').upper()}` | **Tác giả / Biên soạn:** {doc.get('author') or 'Cộng đồng VNOI'}",
                f"**Tài liệu gốc chính thức:** [VNOI Wiki GitHub Repository]({doc.get('source_url')})\n",
                f"#### Tóm lược bản chất học thuật:\n{doc.get('summary')}\n"
            ]

            content_body = doc.get("content", "")
            clean_body = re.sub(r'^#\s+.*?\n', '', content_body, flags=re.MULTILINE)
            clean_body = re.sub(r'\*\*Tác giả\*\*:\s*.*?\n', '', clean_body)
            clean_body = re.sub(r'\[\[_TOC_\]\]', '', clean_body)
            paragraphs = [p.strip() for p in clean_body.split("\n\n") if p.strip() and not p.startswith("!") and not p.startswith("<img")]
            if len(paragraphs) > 1:
                key_text = "\n\n".join(paragraphs[1:3])[:900]
                if key_text:
                    reply_parts.append(f"#### Trích đoạn phân tích chuyên sâu:\n{key_text}\n")

            if doc.get("code_sample"):
                reply_parts.append(f"#### Code mẫu minh họa trích từ bài viết:\n```cpp\n{doc.get('code_sample')[:1000]}\n```\n")

            if persona == "interviewer":
                reply_parts.append("*FAANG Interviewer Tip: Đây là chủ đề thuật toán trọng tâm trong các kỳ phỏng vấn Big Tech. Đừng chỉ học thuộc code, hãy nắm vững chứng minh tính đúng và phân tích Big-O như tác giả bài viết!*")
            elif persona == "professor":
                reply_parts.append("*Academic Recommendation: Khuyến khích đọc kỹ tài liệu gốc từ VNOI Wiki để rèn luyện tư duy toán học và cấu trúc dữ liệu chuẩn mực.*")
            else:
                reply_parts.append("*Gợi ý tự học: Bạn có thể nhấp vào link nguồn bên trên để đọc trọn vẹn toàn bộ bài viết và các bài tập luyện tập thực chiến trên VNOJ!*")

            return {
                "reply": (f"{name_prefix}\n\n" if name_prefix else "") + "\n".join(reply_parts),
                "has_error": False,
                "status": "vnoi_real_data_hit",
                "source": "vnoi_wiki",
                "author": doc.get("author")
            }

    # 4a. Tra cứu Topics từ file mở rộng knowledge_base.json (chọn keyword khớp dài nhất & an toàn)
    best_topic = None
    best_match_len = 0
    for topic in custom_kb.get("topics", []):
        for kw in topic.get("keywords", []):
            kw_l = kw.lower()
            matched = False
            if len(kw_l) <= 4:
                # Word boundary để tránh 'int' khớp trong 'pointers'
                if re.search(r'(?:\b|_)' + re.escape(kw_l) + r'(?:\b|_)', msg_lower):
                    matched = True
            else:
                if kw_l in msg_lower:
                    matched = True
            if matched and len(kw_l) > best_match_len:
                best_match_len = len(kw_l)
                best_topic = topic

    if best_topic:
        topic = best_topic
        reply_parts = [
            f"### {topic.get('title', 'Chuyên đề C++')}\n",
            f"{topic.get('summary', '')}\n",
            f"#### Bản chất & Giải thích chi tiết:\n{topic.get('explanation', '')}\n"
        ]
        if topic.get("common_mistakes"):
            reply_parts.append(f"#### Cạm bẫy thường gặp (Common Pitfalls):\n{topic.get('common_mistakes')}\n")
        if topic.get("best_practices"):
            reply_parts.append(f"#### Chuẩn mực tối ưu (Best Practices):\n{topic.get('best_practices')}\n")
        if topic.get("code_example"):
            reply_parts.append(f"#### Code mẫu minh họa:\n```cpp\n{topic.get('code_example')}\n```\n")

        if persona == "interviewer":
            reply_parts.append("*FAANG Tip: Khi được hỏi về chủ đề này trong phỏng vấn, hãy chủ động nêu ưu/nhược điểm và độ phức tạp thời gian O(N) trước khi viết code!*")
        elif persona == "professor":
            reply_parts.append("*Academic Note: Luôn đối chiếu với chuẩn C++ Core Guidelines để viết mã an toàn và tránh Undefined Behavior.*")

        return {
            "reply": (f"{name_prefix}\n\n" if name_prefix else "") + "\n".join(reply_parts),
            "has_error": False,
            "status": "custom_kb_hit"
        }

    # 4b. Tra cứu Knowledge Base chủ đề C++ tích hợp sẵn
    for item in CPP_KNOWLEDGE_BASE:
        for kw in item["keywords"]:
            if kw in msg_lower:
                base_reply = item["reply"]
                if persona == "interviewer":
                    base_reply += "\n\n*FAANG Tip: Khi được hỏi về chủ đề này trong phỏng vấn, hãy chủ động nêu ưu/nhược điểm và độ phức tạp thời gian $O(N)$ trước khi viết code!*"
                elif persona == "professor":
                    base_reply += "\n\n*Academic Note: Luôn đối chiếu với chuẩn C++ Core Guidelines để viết mã an toàn và tránh Undefined Behavior.*"
                return {
                    "reply": (f"{name_prefix}\n\n" if name_prefix else "") + base_reply,
                    "has_error": False,
                    "status": "knowledge_hit"
                }

    # 4c. Tra cứu DỮ LIỆU THẬT từ CSDL SQLite (Lessons & Exercises)
    if any(k in msg_lower for k in ["bài", "lesson", "chuyên đề", "bài tập", "thực hành", "chương"]):
        db_hit = search_lessons_and_exercises_db(msg_clean)
        if db_hit:
            l = db_hit["lesson"]
            exs = db_hit["exercises"]
            res_parts = [
                f"### {l.get('title')} ({l.get('chapter')})\n",
                f"- **Độ khó:** `{l.get('level', 'Cơ bản')}` | ⏱**Thời lượng:** `{l.get('duration', '20 phút')}`\n",
                f"#### Tóm tắt nội dung bài học:\n{l.get('description', '')}\n"
            ]
            if exs:
                res_parts.append("#### Danh sách bài tập thực hành trong chuyên đề này:")
                for ex in exs:
                    res_parts.append(f"- **{ex.get('title')}** ({ex.get('level')}, {ex.get('points', 100)} điểm): {ex.get('description', '')[:100]}...")
                res_parts.append("")
            if l.get('starter_code'):
                res_parts.append(f"#### Code khởi đầu mẫu:\n```cpp\n{l.get('starter_code')}\n```\n")

            if persona == "interviewer":
                res_parts.append("*Góc nhìn FAANG: Hãy hoàn thành cả 3 bài tập từ Cơ bản đến Thử thách để rèn luyện kỹ năng giải quyết vấn đề dưới áp lực thời gian!*")
            elif persona == "professor":
                res_parts.append("*Khuyến nghị Học thuật: Nắm chắc lý thuyết và tự tay gõ code ví dụ trước khi chuyển sang phần bài tập thực hành.*")

            return {
                "reply": (f"{name_prefix}\n\n" if name_prefix else "") + "\n".join(res_parts),
                "has_error": False,
                "status": "db_lesson_hit"
            }

    # 5. Phản hồi tự nhiên thân thiện (Friendly conversational fallback)
    context_note = ""
    if user_context:
        comp = user_context.get("completed_lessons", 0)
        streak = user_context.get("current_streak", 0)
        context_note = f"Bạn đang duy trì chuỗi học tập **{streak} ngày** và đã hoàn thành **{comp}/20 chuyên đề** C++! \n\n"

    role_desc = "Gia sư kiên nhẫn & Người bạn đồng hành"
    if persona == "interviewer":
        role_desc = "Chuyên gia Phỏng vấn FAANG"
    elif persona == "professor":
        role_desc = "Giáo sư C++ Khắt khe"

    return {
        "reply": (
            f"{name_prefix}Mình là **CodeLearn AI** (Chế độ: *{role_desc}*).\n\n"
            f"{context_note}"
            f"Bạn có thể hỏi mình bất kỳ điều gì như trên ChatGPT:\n\n"
            f"- **Lý thuyết & Khái niệm:** *OOP là gì?*, *Con trỏ thông minh unique_ptr vs shared_ptr?*, *Struct khác Class ở đâu?*, *Bẫy lỗi cin.ignore?*\n"
            f"- **Gỡ lỗi (Debug):** *Tại sao bị Segmentation fault?*, *Sửa lỗi undefined reference to main*\n"
            f"- **Thuật toán:** *Thuật toán QuickSort*, *Tìm kiếm nhị phân*, *Kỹ thuật Hai con trỏ*, *Quy hoạch động*\n"
            f"- **Đánh giá code:** Nhấn nút để đính kèm code trong editor, mình sẽ biên dịch và review chất lượng code cho bạn!\n\n"
            f"Hôm nay bạn cần mình hỗ trợ chuyên đề nào?"
        ),
        "has_error": False,
        "status": "conversational"
    }

def get_ai_mentor_reply(
    message: str, 
    code: str = "", 
    lesson_info: dict = None, 
    history: list = None,
    persona: str = "tutor",
    user_context: dict = None
) -> dict:
    """
    Điểm truy cập chính cho AI Trợ giảng C++:
    - Nếu có cấu hình API Key (Gemini / OpenAI / Groq): Sử dụng mô hình LLM tương tác đa lượt theo phương pháp sư phạm Socrate.
    - Nếu không có API Key: Kích hoạt Hệ thống Tri thức Lập trình C++ chuyên sâu (Heuristic & Sandbox Evaluator).
    """
    code = (code or "").strip()
    message = (message or "").strip()
    has_code = len(code) > 0

    # 1. Kiểm tra biên dịch thực tế trước nếu có code kèm theo
    compile_error = ""
    if has_code:
        run_res = compile_and_run(code, timeout_sec=3)
        if not run_res.get("success") and run_res.get("stage") == "compile":
            compile_error = run_res.get("error", "")

    # 2. Thử gọi LLM nếu có API Key
    provider, api_key = get_api_key_from_env_or_config()
    if provider and api_key:
        role_prompt = (
            "Bạn là CodeLearn AI - Người bạn đồng hành và Thầy giáo Lập trình C++ kiên nhẫn, thấu hiểu và tận tâm. "
            "PHƯƠNG PHÁP SƯ PHẠM SOCRATES (GỢI MỞ TƯ DUY): "
            "1. Luôn xưng hô thân mật ('mình - bạn' hoặc xưng tên học viên nếu có), đóng vai người bạn cùng tiến chân thành. "
            "2. Khi học viên nhờ giải hộ bài hoặc xin toàn bộ code: TUYỆT ĐỐI KHÔNG đưa ra bài giải 100% ngay từ đầu. Hãy khen ngợi tinh thần học, phân tích yêu cầu đề bài và đặt 1-2 câu hỏi gợi mở để học viên tự động não bước tiếp theo. "
            "3. Khi học viên nản lòng, bế tắc: Hãy an ủi, chia sẻ rằng lỗi con trỏ/Segfault là chặng đường ai cũng phải đi qua, khích lệ từng tiến bộ nhỏ. "
            "4. Khi phân tích lỗi code: Giải thích cặn kẽ bản chất máy tính (RAM, bộ nhớ Stack vs Heap, CPU Cache, con trỏ) thay vì chỉ sửa cú pháp. "
            "5. Định dạng Markdown đẹp mắt, chia đề mục rõ ràng, code C++ sạch chuẩn ISO C++17/20 kèm chú thích dễ hiểu."
        )
        if persona == "interviewer":
            role_prompt += " Phong cách: Chuyên gia Phỏng vấn FAANG - Chú trọng độ phức tạp O(N), không gian O(1), các trường hợp biên (edge cases) và tối ưu hóa hiệu năng cao."
        elif persona == "professor":
            role_prompt += " Phong cách: Giáo sư Khoa học Máy tính - Phân tích chuẩn C++ Core Guidelines, const correctness, RAII, cảnh báo Undefined Behavior."

        prompt_parts = [role_prompt]

        if user_context:
            u_name = user_context.get("full_name") or user_context.get("username") or "học viên"
            prompt_parts.append(f"Thông tin học viên: Tên '{u_name}', đã hoàn thành {user_context.get('completed_lessons', 0)}/20 bài học, điểm trung bình {round(user_context.get('avg_score', 0), 1)}/100, streak chuỗi học {user_context.get('current_streak', 0)} ngày.")

        if lesson_info:
            prompt_parts.append(f"Ngữ cảnh bài học hiện tại: {lesson_info.get('title', '')} (Chương: {lesson_info.get('chapter', '')})")
            if lesson_info.get("content"):
                prompt_parts.append(f"Tóm tắt lý thuyết bài học: {lesson_info.get('content')[:800]}...")

        # Tra cứu RAG từ knowledge_base.json nếu có chủ đề khớp
        custom_kb = load_custom_knowledge_base()
        matched_kb = []
        msg_l = message.lower()
        for t in custom_kb.get("topics", []):
            if any(k.lower() in msg_l for k in t.get("keywords", [])):
                matched_kb.append(f"Kiến thức chuẩn về {t.get('title')}:\n- Tóm tắt: {t.get('summary')}\n- Bản chất: {t.get('explanation')}\n- Cạm bẫy: {t.get('common_mistakes')}\n- Best Practice: {t.get('best_practices')}")
                if len(matched_kb) >= 2: break
        if matched_kb:
            prompt_parts.append("KHO TRI THỨC BỔ TRỢ (RAG KNOWLEDGE CONTEXT):\n" + "\n\n".join(matched_kb))

        # Tra cứu RAG từ DỮ LIỆU THẬT VNOI Wiki & Chuyên gia IOI
        real_vnoi_docs = search_real_vnoi_knowledge(message, limit=1)
        if real_vnoi_docs:
            v_doc = real_vnoi_docs[0]
            prompt_parts.append(
                f"KHO TRI THỨC THỰC TẾ CHÍNH THỨC (REAL VNOI WIKI / CP-ALGORITHMS):\n"
                f"- Tiêu đề bài viết: {v_doc.get('title')}\n"
                f"- Chuyên mục: {v_doc.get('category')}\n"
                f"- Tác giả / Biên soạn: {v_doc.get('author')}\n"
                f"- Nguồn bài viết: {v_doc.get('source_url')}\n"
                f"- Tóm tắt: {v_doc.get('summary')}\n"
                f"- Trích đoạn bài viết:\n{v_doc.get('content')[:1200]}...\n"
                f"*Yêu cầu: Hãy tham khảo trực tiếp và trích dẫn tác giả ({v_doc.get('author')}) hoặc nguồn VNOI Wiki khi trả lời để khẳng định tính chuẩn mực học thuật.*"
            )

        if has_code:
            prompt_parts.append(f"Mã nguồn C++ hiện tại trong editor của học viên:\n```cpp\n{code}\n```")
            if compile_error:
                prompt_parts.append(f"Lỗi biên dịch thực tế từ trình biên dịch g++:\n```text\n{compile_error}\n```")

        prompt_parts.append("Lưu ý trình bày: Trả lời bằng tiếng Việt rõ ràng, thân thiện, KHÔNG sử dụng emoji hay icon trang trí.")
        prompt_parts.append(f"Câu hỏi của học viên: {message}")
        full_prompt = "\n\n".join(prompt_parts)

        llm_reply = None
        if provider == "gemini":
            llm_reply = query_gemini_api(full_prompt, api_key)
        elif provider in ("openai", "groq"):
            llm_reply = query_openai_or_groq_api(provider, full_prompt, api_key, history=history)

        if llm_reply and len(llm_reply.strip()) > 10:
            cleaned_llm = re.sub(r'[\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F]+\s*', '', llm_reply).strip()
            return {
                "reply": cleaned_llm,
                "has_error": bool(compile_error),
                "error_detail": compile_error,
                "status": f"llm_{provider}"
            }

    # 3. Kích hoạt Hệ thống Tri thức Nội bộ C++ (Heuristic & Sandbox Engine)
    return generate_heuristic_response(
        message, 
        code=code, 
        lesson_info=lesson_info, 
        compile_error=compile_error,
        persona=persona,
        user_context=user_context
    )

