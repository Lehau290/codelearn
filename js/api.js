
/**
 * CodeLearn C++ - Client API SDK
 * File: js/api.js
 * Giao tiếp với Python Backend & G++ Compiler Sandbox
 */

(function () {
    "use strict";

    // Tự động nhận diện API URL & Môi trường chạy (Localhost + Link trực tuyến):
    const hasWindow = typeof window !== "undefined";
    const isHttps = hasWindow && window.location.protocol === "https:";
    const isFile = hasWindow && window.location.protocol === "file:";
    const hostname = hasWindow ? window.location.hostname : "";
    const isLocalhost = hostname === "localhost" || hostname === "127.0.0.1";
    const isDirectBackend = hasWindow && ["5000", "5001", "5002"].includes(window.location.port);
    const isGitHubPages = hostname.endsWith("github.io");
    const isStaticHosted = isGitHubPages;

    const CUSTOM_API_KEY = "codelearn_api_url";
    const SYNC_QUEUE_KEY = "codelearn_sync_queue";

    // Hỗ trợ truyền ?api=https://... trên URL để gắn link backend trực tuyến
    if (hasWindow && window.location.search) {
        try {
            const urlParams = new URLSearchParams(window.location.search);
            const paramApi = urlParams.get("api");
            if (paramApi) {
                const cleanUrl = paramApi.replace(/\/+$/, "");
                localStorage.setItem(CUSTOM_API_KEY, cleanUrl.endsWith("/api") ? cleanUrl : `${cleanUrl}/api`);
            }
        } catch (_) {}
    }

    function resolveInitialBaseUrl() {
        const customUrl = (hasWindow && window.CODELEARN_API_URL) || localStorage.getItem(CUSTOM_API_KEY) || "";
        if (customUrl) {
            const clean = customUrl.replace(/\/+$/, "");
            return clean.endsWith("/api") ? clean : `${clean}/api`;
        }
        if (isDirectBackend) return "/api";
        if (hasWindow && !isFile && !isLocalhost && !isGitHubPages) {
            // Link trực tuyến (Render, Railway, Ngrok, Cloudflare Tunnel, VPS...)
            return `${window.location.origin}/api`;
        }
        return "http://localhost:5000/api";
    }

    let API_BASE_URL = resolveInitialBaseUrl();

    const TOKEN_KEY = "cpp_backend_token";

    let _backendAvailable = null;
    let _lastHealthCheck = 0;

    function getToken() {
        return localStorage.getItem(TOKEN_KEY) || "";
    }

    function setToken(token) {
        if (token) {
            localStorage.setItem(TOKEN_KEY, token);
        } else {
            localStorage.removeItem(TOKEN_KEY);
        }
    }

    function setBaseUrl(url) {
        if (!url) {
            localStorage.removeItem(CUSTOM_API_KEY);
        } else {
            const clean = String(url).trim().replace(/\/+$/, "");
            localStorage.setItem(CUSTOM_API_KEY, clean.endsWith("/api") ? clean : `${clean}/api`);
        }
        API_BASE_URL = resolveInitialBaseUrl();
        _backendAvailable = null;
        _lastHealthCheck = 0;
        return API_BASE_URL;
    }

    function enqueueSync(endpoint, method, bodyObj) {
        try {
            const queue = JSON.parse(localStorage.getItem(SYNC_QUEUE_KEY) || "[]");
            // Gộp các bản ghi trùng endpoint + lessonId để giữ bản mới nhất
            const filtered = queue.filter(item => {
                if (item.endpoint === "/progress" && endpoint === "/progress") {
                    return item.body?.lessonId !== bodyObj?.lessonId;
                }
                if (item.endpoint === "/user/profile" && endpoint === "/user/profile") {
                    return false;
                }
                return true;
            });
            filtered.push({
                endpoint,
                method,
                body: bodyObj,
                queuedAt: new Date().toISOString()
            });
            localStorage.setItem(SYNC_QUEUE_KEY, JSON.stringify(filtered));
        } catch (_) {}
    }

    async function flushSyncQueue() {
        if (!getToken()) return 0;
        let queue = [];
        try {
            queue = JSON.parse(localStorage.getItem(SYNC_QUEUE_KEY) || "[]");
        } catch (_) {
            return 0;
        }
        if (!Array.isArray(queue) || queue.length === 0) return 0;

        const remaining = [];
        let synced = 0;
        for (const item of queue) {
            try {
                await request(item.endpoint, {
                    method: item.method || "POST",
                    body: JSON.stringify(item.body || {})
                });
                synced++;
            } catch (e) {
                remaining.push(item);
            }
        }
        try {
            localStorage.setItem(SYNC_QUEUE_KEY, JSON.stringify(remaining));
        } catch (_) {}
        return synced;
    }

    async function checkHealth() {
        const customUrl = localStorage.getItem(CUSTOM_API_KEY);
        if (isGitHubPages && !customUrl) {
            // Trên GitHub Pages (HTTPS) không có link backend trực tuyến -> Offline-First
            _backendAvailable = false;
            return false;
        }

        // Cache health check for 10 seconds
        const now = Date.now();
        if (_backendAvailable !== null && now - _lastHealthCheck < 10000) {
            return _backendAvailable;
        }

        const candidateUrls = [API_BASE_URL];
        if (!isDirectBackend && API_BASE_URL.includes(":5000")) {
            candidateUrls.push("http://localhost:5001/api");
        }

        for (const base of candidateUrls) {
            try {
                const controller = new AbortController();
                const timeoutId = setTimeout(() => controller.abort(), 1800);
                const res = await fetch(`${base}/health`, { signal: controller.signal });
                clearTimeout(timeoutId);
                if (res.ok) {
                    API_BASE_URL = base;
                    _backendAvailable = true;
                    _lastHealthCheck = now;
                    // Tự động đồng bộ dữ liệu offline đang chờ vào CSDL ngay khi kết nối lại
                    flushSyncQueue().catch(() => {});
                    return true;
                }
            } catch (e) {
                // Thử ứng viên tiếp theo
            }
        }

        _backendAvailable = false;
        _lastHealthCheck = now;
        return false;
    }

    if (hasWindow) {
        window.addEventListener("online", () => {
            _backendAvailable = null;
            checkHealth();
        });
        // Tự động kiểm tra & đồng bộ hàng đợi khi tải trang
        setTimeout(() => {
            checkHealth().catch(() => {});
        }, 600);
    }

    async function request(endpoint, options = {}) {
        const url = `${API_BASE_URL}${endpoint}`;
        const headers = {
            "Content-Type": "application/json",
            ...(options.headers || {})
        };

        const token = getToken();
        if (token) {
            headers["Authorization"] = `Bearer ${token}`;
        }

        try {
            const res = await fetch(url, {
                ...options,
                headers
            });

            const data = await res.json().catch(() => ({}));
            if (!res.ok) {
                const errorMsg = data.error || `Lỗi máy chủ (${res.status})`;
                throw new Error(errorMsg);
            }
            return data;
        } catch (err) {
            console.warn(`[CodeLearnApi] Request ${endpoint} failed:`, err.message);
            throw err;
        }
    }

    // Export window.CodeLearnApi
    window.CodeLearnApi = {
        get API_BASE_URL() { return API_BASE_URL; },
        isStaticHosted,
        getToken,
        setToken,
        setBaseUrl,
        checkHealth,
        flushSyncQueue,

        // -----------------------------------------------------
        // Authentication
        // -----------------------------------------------------
        auth: {
            async login(identity, password) {
                const data = await request("/auth/login", {
                    method: "POST",
                    body: JSON.stringify({ username: identity, password })
                });
                if (data.token) {
                    setToken(data.token);
                }
                return data;
            },

            async register(username, email, password, fullName = "") {
                const data = await request("/auth/register", {
                    method: "POST",
                    body: JSON.stringify({ username, email, password, fullName })
                });
                if (data.token) {
                    setToken(data.token);
                }
                return data;
            },

            async getMe() {
                return request("/auth/me");
            },

            async logout() {
                try {
                    await request("/auth/logout", { method: "POST" });
                } catch (e) {
                    // Ignore error on logout
                }
                setToken("");
            }
        },

        // -----------------------------------------------------
        // Lessons
        // -----------------------------------------------------
        lessons: {
            async getAll() {
                return request("/lessons");
            },

            async getById(id) {
                return request(`/lessons/${id}`);
            },

            async create(lessonData) {
                return request("/lessons", {
                    method: "POST",
                    body: JSON.stringify(lessonData)
                });
            },

            async update(id, lessonData) {
                return request(`/lessons/${id}`, {
                    method: "PUT",
                    body: JSON.stringify(lessonData)
                });
            },

            async delete(id) {
                return request(`/lessons/${id}`, {
                    method: "DELETE"
                });
            }
        },

        // -----------------------------------------------------
        // Real C++ Compiler & AI Evaluator
        // -----------------------------------------------------
        compiler: {
            async compile(code, input = "", timeout = 5) {
                return request("/compile", {
                    method: "POST",
                    body: JSON.stringify({ code, input, timeout })
                });
            },

            async submitExercise(lessonId, exerciseId, code, input = "") {
                return request("/submit-exercise", {
                    method: "POST",
                    body: JSON.stringify({ lessonId, exerciseId, code, input })
                });
            }
        },

        // -----------------------------------------------------
        // AI Mentor
        // -----------------------------------------------------
        ai: {
            async ask(message, code = "", lessonId = "", history = [], persona = "tutor") {
                return request("/ai/ask", {
                    method: "POST",
                    body: JSON.stringify({ message, code, lessonId, history, persona })
                });
            },
            async getHistory(lessonId = "") {
                const qs = lessonId ? `?lessonId=${encodeURIComponent(lessonId)}` : "";
                return request(`/ai/history${qs}`);
            },
            async clearHistory(lessonId = "") {
                const qs = lessonId ? `?lessonId=${encodeURIComponent(lessonId)}` : "";
                return request(`/ai/history${qs}`, {
                    method: "DELETE"
                });
            },
            async getConfig() {
                return request("/ai/config");
            },
            async setConfig(configData) {
                return request("/ai/config", {
                    method: "POST",
                    body: JSON.stringify(configData)
                });
            }
        },

        // -----------------------------------------------------
        // Progress & Learning
        // -----------------------------------------------------
        progress: {
            async get() {
                return request("/progress");
            },

            async save(lessonId, code, status = "in_progress", score = 0) {
                const payload = { lessonId, code, status, score };
                try {
                    return await request("/progress", {
                        method: "POST",
                        body: JSON.stringify(payload)
                    });
                } catch (err) {
                    enqueueSync("/progress", "POST", payload);
                    return { offlineQueued: true, message: "Đã lưu cục bộ, sẽ tự động đồng bộ vào CSDL khi máy chủ hoạt động." };
                }
            },

            async reset() {
                return request("/progress/reset", {
                    method: "POST"
                });
            }
        },

        // -----------------------------------------------------
        // User Profile
        // -----------------------------------------------------
        user: {
            async getProfile() {
                return request("/user/profile");
            },

            async updateProfile(profileData) {
                try {
                    return await request("/user/profile", {
                        method: "PUT",
                        body: JSON.stringify(profileData)
                    });
                } catch (err) {
                    enqueueSync("/user/profile", "PUT", profileData);
                    return { offlineQueued: true, message: "Đã lưu hồ sơ cục bộ, sẽ tự động đồng bộ vào CSDL." };
                }
            },

            async changePassword(oldPassword, newPassword) {
                return request("/user/password", {
                    method: "PUT",
                    body: JSON.stringify({ oldPassword, newPassword })
                });
            }
        },

        // -----------------------------------------------------
        // Leaderboard
        // -----------------------------------------------------
        leaderboard: {
            async get() {
                return request("/leaderboard");
            }
        },

        // -----------------------------------------------------
        // Admin
        // -----------------------------------------------------
        admin: {
            async getStats() {
                return request("/admin/stats");
            },

            async getAnalytics() {
                return request("/admin/analytics");
            },

            async getUsers() {
                return request("/admin/users");
            },

            async createUser(data) {
                return request("/admin/users", {
                    method: "POST",
                    body: JSON.stringify(data)
                });
            },

            async updateUser(userId, data) {
                return request(`/admin/users/${encodeURIComponent(userId)}`, {
                    method: "PUT",
                    body: JSON.stringify(data)
                });
            },

            async changeUserRole(userId, role) {
                return request(`/admin/users/${encodeURIComponent(userId)}/role`, {
                    method: "PUT",
                    body: JSON.stringify({ role })
                });
            },

            async deleteUser(userId) {
                return request(`/admin/users/${encodeURIComponent(userId)}`, {
                    method: "DELETE"
                });
            },

            async getExercises(lessonId = "") {
                const q = lessonId ? `?lessonId=${encodeURIComponent(lessonId)}` : "";
                return request(`/admin/exercises${q}`);
            },

            async createExercise(data) {
                return request("/admin/exercises", {
                    method: "POST",
                    body: JSON.stringify(data)
                });
            },

            async updateExercise(id, data) {
                return request(`/admin/exercises/${encodeURIComponent(id)}`, {
                    method: "PUT",
                    body: JSON.stringify(data)
                });
            },

            async deleteExercise(id, lessonId = "") {
                const q = lessonId ? `?lessonId=${encodeURIComponent(lessonId)}` : "";
                return request(`/admin/exercises/${encodeURIComponent(id)}${q}`, {
                    method: "DELETE"
                });
            },

            async getSubmissions(limit = 50) {
                return request(`/admin/submissions?limit=${limit}`);
            },

            async getAiChats(limit = 50) {
                return request(`/admin/ai-chats?limit=${limit}`);
            },

            async getAiKnowledge() {
                return request("/admin/ai-knowledge");
            },

            async syncAiKnowledge() {
                return request("/admin/ai-knowledge/sync", { method: "POST" });
            },

            async createLesson(data) {
                return request("/lessons", {
                    method: "POST",
                    body: JSON.stringify(data)
                });
            },

            async updateLesson(id, data) {
                return request(`/lessons/${encodeURIComponent(id)}`, {
                    method: "PUT",
                    body: JSON.stringify(data)
                });
            },

            async deleteLesson(id) {
                return request(`/lessons/${encodeURIComponent(id)}`, {
                    method: "DELETE"
                });
            },

            database: {
                async getStats() {
                    return request("/admin/database/stats");
                },

                async backup() {
                    return request("/admin/database/backup", { method: "POST" });
                },

                async export() {
                    return request("/admin/database/export", { method: "POST" });
                }
            }
        },

        // -----------------------------------------------------
        // Certificates
        // -----------------------------------------------------
        certificates: {
            async claim(courseName = "C++ Master Foundation") {
                return request("/certificates/claim", {
                    method: "POST",
                    body: JSON.stringify({ courseName })
                });
            },

            async getMe() {
                return request("/certificates/me");
            },

            async verify(code) {
                return request(`/certificates/verify?code=${encodeURIComponent(code)}`);
            }
        },

        // -----------------------------------------------------
        // Achievements
        // -----------------------------------------------------
        achievements: {
            async get() {
                return request("/achievements");
            }
        },

        // -----------------------------------------------------
        // Comments & Discussions
        // -----------------------------------------------------
        comments: {
            async getByLesson(lessonId) {
                return request(`/lessons/${encodeURIComponent(lessonId)}/comments`);
            },

            async post(lessonId, content, parentId = null) {
                return request(`/lessons/${encodeURIComponent(lessonId)}/comments`, {
                    method: "POST",
                    body: JSON.stringify({ content, parentId })
                });
            }
        }
    };

    // Auto check health on load
    checkHealth().then(isOnline => {
        if (isOnline) {
            console.log("[CodeLearn C++] Đã kết nối thành công với Python Backend & Trình biên dịch G++ 13.2.0!");
        } else {
            console.log("[CodeLearn C++] Đang chạy chế độ Offline-First (localStorage). Chạy `python run_server.py` để kích hoạt Backend!");
        }
    });

})();
