#ifndef UNICODE
#define UNICODE
#endif
#ifndef _UNICODE
#define _UNICODE
#endif
#define WIN32_LEAN_AND_MEAN

#include <windows.h>
#include <winhttp.h>
#include <shlobj.h>

#include <algorithm>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <set>
#include <sstream>
#include <string>
#include <vector>

namespace fs = std::filesystem;

static const wchar_t* DEFAULT_OWNER = L"made-in-abyss";
static const wchar_t* DEFAULT_REPO  = L"Agili-CLI";
static const wchar_t* DEFAULT_BRANCH = L"main";

static BOOL WINAPI ignore_ctrl_in_parent(DWORD ctrl_type) {
    if (ctrl_type == CTRL_C_EVENT || ctrl_type == CTRL_BREAK_EVENT) {
        return TRUE;
    }
    return FALSE;
}

static std::string trim_ascii(std::string s) {
    auto not_space = [](unsigned char ch) { return !std::isspace(ch); };
    s.erase(s.begin(), std::find_if(s.begin(), s.end(), not_space));
    s.erase(std::find_if(s.rbegin(), s.rend(), not_space).base(), s.end());
    return s;
}

static std::wstring to_wide(const std::string& s) {
    if (s.empty()) return L"";
    int n = MultiByteToWideChar(CP_UTF8, 0, s.data(), (int)s.size(), nullptr, 0);
    std::wstring w(n, L'\0');
    MultiByteToWideChar(CP_UTF8, 0, s.data(), (int)s.size(), w.data(), n);
    return w;
}

static std::string to_utf8(const std::wstring& w) {
    if (w.empty()) return "";
    int n = WideCharToMultiByte(CP_UTF8, 0, w.data(), (int)w.size(), nullptr, 0, nullptr, nullptr);
    std::string s(n, '\0');
    WideCharToMultiByte(CP_UTF8, 0, w.data(), (int)w.size(), s.data(), n, nullptr, nullptr);
    return s;
}

static std::string read_text_file(const fs::path& p) {
    std::ifstream f(p, std::ios::binary);
    if (!f) return "";
    std::ostringstream ss;
    ss << f.rdbuf();
    return ss.str();
}

static bool write_text_file(const fs::path& p, const std::string& data) {
    std::ofstream f(p, std::ios::binary | std::ios::trunc);
    if (!f) return false;
    f.write(data.data(), (std::streamsize)data.size());
    return f.good();
}

static bool http_get(
    const std::wstring& url,
    const std::wstring& extra_headers,
    std::string* out_mem,
    const fs::path* out_file,
    int timeout_ms,
    DWORD* out_status = nullptr
) {
    URL_COMPONENTS uc{};
    wchar_t host[256]{};
    wchar_t path[2048]{};
    uc.dwStructSize = sizeof(uc);
    uc.lpszHostName = host;
    uc.dwHostNameLength = 256;
    uc.lpszUrlPath = path;
    uc.dwUrlPathLength = 2048;

    if (!WinHttpCrackUrl(url.c_str(), (DWORD)url.size(), 0, &uc)) {
        return false;
    }

    HINTERNET session = WinHttpOpen(
        L"AgiliCLI-Launcher/1.0",
        WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY,
        WINHTTP_NO_PROXY_NAME,
        WINHTTP_NO_PROXY_BYPASS,
        0
    );
    if (!session) return false;

    WinHttpSetTimeouts(session, timeout_ms, timeout_ms, timeout_ms, timeout_ms);

    HINTERNET connect = WinHttpConnect(session, host, uc.nPort, 0);
    if (!connect) {
        WinHttpCloseHandle(session);
        return false;
    }

    DWORD flags = (uc.nScheme == INTERNET_SCHEME_HTTPS) ? WINHTTP_FLAG_SECURE : 0;
    HINTERNET req = WinHttpOpenRequest(
        connect, L"GET", path, nullptr, WINHTTP_NO_REFERER, WINHTTP_DEFAULT_ACCEPT_TYPES, flags
    );
    if (!req) {
        WinHttpCloseHandle(connect);
        WinHttpCloseHandle(session);
        return false;
    }

    DWORD redir = WINHTTP_OPTION_REDIRECT_POLICY_ALWAYS;
    WinHttpSetOption(req, WINHTTP_OPTION_REDIRECT_POLICY, &redir, sizeof(redir));

    if (!extra_headers.empty()) {
        WinHttpAddRequestHeaders(req, extra_headers.c_str(), (DWORD)-1L, WINHTTP_ADDREQ_FLAG_ADD);
    }

    bool ok = false;
    if (WinHttpSendRequest(req, WINHTTP_NO_ADDITIONAL_HEADERS, 0, WINHTTP_NO_REQUEST_DATA, 0, 0, 0) &&
        WinHttpReceiveResponse(req, nullptr)) {
        DWORD status = 0;
        DWORD sz = sizeof(status);
        if (WinHttpQueryHeaders(
                req,
                WINHTTP_QUERY_STATUS_CODE | WINHTTP_QUERY_FLAG_NUMBER,
                WINHTTP_HEADER_NAME_BY_INDEX,
                &status,
                &sz,
                WINHTTP_NO_HEADER_INDEX
            )) {
            if (out_status) *out_status = status;
            if (status == 200) {
                std::ofstream file_stream;
                if (out_file) {
                    file_stream.open(*out_file, std::ios::binary | std::ios::trunc);
                    if (!file_stream) {
                        WinHttpCloseHandle(req);
                        WinHttpCloseHandle(connect);
                        WinHttpCloseHandle(session);
                        return false;
                    }
                }
                if (out_mem) out_mem->clear();

                char buf[16384];
                DWORD avail = 0;
                ok = true;
                while (WinHttpQueryDataAvailable(req, &avail) && avail > 0) {
                    DWORD to_read = std::min<DWORD>(avail, sizeof(buf));
                    DWORD read_bytes = 0;
                    if (!WinHttpReadData(req, buf, to_read, &read_bytes) || read_bytes == 0) {
                        ok = false;
                        break;
                    }
                    if (out_mem) out_mem->append(buf, read_bytes);
                    if (out_file) {
                        file_stream.write(buf, (std::streamsize)read_bytes);
                        if (!file_stream) {
                            ok = false;
                            break;
                        }
                    }
                }
            }
        }
    }

    WinHttpCloseHandle(req);
    WinHttpCloseHandle(connect);
    WinHttpCloseHandle(session);
    return ok;
}

static int run_process(const std::wstring& cmdline, bool quiet, const fs::path* cwd = nullptr) {
    STARTUPINFOW si{};
    si.cb = sizeof(si);
    HANDLE nul_handle = INVALID_HANDLE_VALUE;
    if (quiet) {
        SECURITY_ATTRIBUTES sa{sizeof(sa), nullptr, TRUE};
        nul_handle = CreateFileW(L"NUL", GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE, &sa, OPEN_EXISTING, 0, nullptr);
        si.dwFlags = STARTF_USESTDHANDLES;
        si.hStdInput = nul_handle;
        si.hStdOutput = nul_handle;
        si.hStdError = nul_handle;
    }

    PROCESS_INFORMATION pi{};
    std::wstring mut = cmdline;
    BOOL created = CreateProcessW(
        nullptr,
        mut.data(),
        nullptr,
        nullptr,
        quiet ? TRUE : TRUE,
        0,
        nullptr,
        cwd ? cwd->c_str() : nullptr,
        &si,
        &pi
    );

    if (nul_handle != INVALID_HANDLE_VALUE) CloseHandle(nul_handle);
    if (!created) return -1;

    WaitForSingleObject(pi.hProcess, INFINITE);
    DWORD exit_code = 1;
    GetExitCodeProcess(pi.hProcess, &exit_code);
    CloseHandle(pi.hProcess);
    CloseHandle(pi.hThread);
    return (int)exit_code;
}

static fs::path get_exe_dir() {
    wchar_t buf[MAX_PATH]{};
    GetModuleFileNameW(nullptr, buf, MAX_PATH);
    return fs::path(buf).parent_path();
}

static fs::path get_local_app_data() {
    wchar_t path[MAX_PATH]{};
    if (SUCCEEDED(SHGetFolderPathW(nullptr, CSIDL_LOCAL_APPDATA, nullptr, 0, path))) {
        return fs::path(path);
    }
    const wchar_t* env = _wgetenv(L"LOCALAPPDATA");
    return env ? fs::path(env) : get_exe_dir();
}

static std::wstring find_system_python() {
    const wchar_t* candidates[] = {L"python", L"py -3"};
    for (const wchar_t* cand : candidates) {
        std::wstring check = std::wstring(cand) + L" -c \"import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)\"";
        if (run_process(check, true) == 0) {
            return cand;
        }
    }
    return L"";
}

static bool extract_zip(const fs::path& zip_path, const fs::path& dest_dir) {
    std::error_code ec;
    fs::create_directories(dest_dir, ec);
    std::wstring tar_cmd = L"tar.exe -xf \"" + zip_path.wstring() + L"\" -C \"" + dest_dir.wstring() + L"\"";
    if (run_process(tar_cmd, true) == 0) return true;

    std::wstring ps_cmd =
        L"powershell -NoProfile -NonInteractive -Command \"Expand-Archive -LiteralPath '" +
        zip_path.wstring() + L"' -DestinationPath '" + dest_dir.wstring() + L"' -Force\"";
    return run_process(ps_cmd, true) == 0;
}

static bool sync_repo_tree(const fs::path& src_root, const fs::path& dst_root) {
    static const std::set<std::wstring> preserve_files = {
        L".env",
        L"setting.json",
        L"mcp.json",
        L".agili_notes.json",
        L".version",
    };
    static const std::set<std::wstring> skip_top_dirs = {
        L".git",
        L"chats",
        L"launcher",
        L"dist",
        L"__pycache__",
        L".vscode",
    };

    std::error_code ec;
    fs::create_directories(dst_root, ec);

    for (auto it = fs::recursive_directory_iterator(src_root, ec);
         it != fs::recursive_directory_iterator();
         it.increment(ec)) {
        if (ec) return false;
        fs::path rel = fs::relative(it->path(), src_root, ec);
        if (ec || rel.empty()) continue;

        std::wstring first = rel.begin()->wstring();
        std::wstring first_low = first;
        std::transform(first_low.begin(), first_low.end(), first_low.begin(), ::towlower);
        if (skip_top_dirs.count(first_low)) {
            if (it->is_directory()) it.disable_recursion_pending();
            continue;
        }

        fs::path target = dst_root / rel;
        if (it->is_directory()) {
            fs::create_directories(target, ec);
            continue;
        }

        std::wstring fname_low = rel.filename().wstring();
        std::transform(fname_low.begin(), fname_low.end(), fname_low.begin(), ::towlower);
        if (rel.parent_path().empty() && preserve_files.count(fname_low) && fs::exists(target)) {
            continue;
        }

        fs::create_directories(target.parent_path(), ec);
        fs::copy_file(it->path(), target, fs::copy_options::overwrite_existing, ec);
        if (ec) return false;
    }
    return true;
}

static bool update_from_github(
    const fs::path& app_dir,
    const std::wstring& branch,
    const std::string& remote_sha
) {
    std::wstring zip_url =
        std::wstring(L"https://github.com/") + DEFAULT_OWNER + L"/" + DEFAULT_REPO +
        L"/archive/refs/heads/" + branch + L".zip";

    DWORD pid = GetCurrentProcessId();
    fs::path tmp = fs::temp_directory_path();
    fs::path zip_path = tmp / (L"agili_cli_" + std::to_wstring(pid) + L".zip");
    fs::path stage_dir = tmp / (L"agili_stage_" + std::to_wstring(pid));

    std::error_code ec;
    fs::remove(zip_path, ec);
    fs::remove_all(stage_dir, ec);

    std::cout << "[AgiliCLI] Downloading latest code from GitHub (" << to_utf8(branch) << ")...\n" << std::flush;
    DWORD status = 0;
    if (!http_get(zip_url, L"", nullptr, &zip_path, 30000, &status)) {
        std::cerr << "[AgiliCLI] Download failed (HTTP " << status << ").\n";
        fs::remove(zip_path, ec);
        return false;
    }

    if (!extract_zip(zip_path, stage_dir)) {
        std::cerr << "[AgiliCLI] Failed to extract update archive.\n";
        fs::remove(zip_path, ec);
        fs::remove_all(stage_dir, ec);
        return false;
    }

    fs::path extracted_root;
    for (const auto& entry : fs::directory_iterator(stage_dir, ec)) {
        if (entry.is_directory()) {
            extracted_root = entry.path();
            break;
        }
    }

    bool ok = !extracted_root.empty() && sync_repo_tree(extracted_root, app_dir);
    if (ok) {
        write_text_file(app_dir / L".version", remote_sha.empty() ? "unknown" : remote_sha);
        std::cout << "[AgiliCLI] Updated to "
                  << (remote_sha.empty() ? "latest" : remote_sha.substr(0, 7)) << ".\n" << std::flush;
    } else {
        std::cerr << "[AgiliCLI] Failed to sync extracted files.\n";
    }

    fs::remove(zip_path, ec);
    fs::remove_all(stage_dir, ec);
    return ok;
}

static bool ensure_venv_and_deps(const fs::path& app_dir, const fs::path& venv_dir) {
    fs::path venv_py = venv_dir / L"Scripts" / L"python.exe";
    if (!fs::exists(venv_py)) {
        std::wstring sys_py = find_system_python();
        if (sys_py.empty()) {
            std::cerr << "[AgiliCLI] Error: Python 3.10+ not found on PATH.\n"
                      << "Install Python first, e.g.: winget install Python.Python.3.13\n";
            return false;
        }
        std::cout << "[AgiliCLI] Creating isolated Python environment...\n" << std::flush;
        std::wstring mk_venv = sys_py + L" -m venv \"" + venv_dir.wstring() + L"\"";
        if (run_process(mk_venv, false) != 0 || !fs::exists(venv_py)) {
            std::cerr << "[AgiliCLI] Failed to create venv.\n";
            return false;
        }
    }

    fs::path req_file = app_dir / L"requirements.txt";
    fs::path stamp_file = venv_dir / L".req_stamp";
    if (fs::exists(req_file)) {
        std::string req_data = read_text_file(req_file);
        std::string stamp_data = read_text_file(stamp_file);
        if (req_data != stamp_data) {
            std::cout << "[AgiliCLI] Installing/updating dependencies...\n" << std::flush;
            std::wstring pip_cmd =
                L"\"" + venv_py.wstring() + L"\" -m pip install --disable-pip-version-check -q -r \"" +
                req_file.wstring() + L"\"";
            if (run_process(pip_cmd, false) != 0) {
                std::cerr << "[AgiliCLI] Dependency install failed.\n";
                return false;
            }
            write_text_file(stamp_file, req_data);
        }
    }
    return true;
}

static void ensure_api_key(const fs::path& app_dir) {
    fs::path app_env = app_dir / L".env";
    if (fs::exists(app_env)) return;

    fs::path exe_env = get_exe_dir() / L".env";
    std::error_code ec;
    if (fs::exists(exe_env)) {
        fs::copy_file(exe_env, app_env, fs::copy_options::overwrite_existing, ec);
        return;
    }
    if (fs::exists(fs::current_path() / L".env")) return;
    const wchar_t* env_key = _wgetenv(L"NVIDIA_KEY");
    if (env_key && *env_key) return;

    std::cout << "[AgiliCLI] First-time setup: enter your NVIDIA_KEY (saved to "
              << to_utf8(app_env.wstring()) << "): ";
    std::string key;
    std::getline(std::cin, key);
    key = trim_ascii(key);
    if (!key.empty()) {
        write_text_file(app_env, "NVIDIA_KEY=" + key + "\n");
    }
}

static void print_help() {
    std::cout
        << "AgiliCLI Launcher (pulls updates from github.com/made-in-abyss/Agili-CLI)\n\n"
        << "Usage: agili-cli.exe [options]\n"
        << "  --update          Force update from GitHub before launching\n"
        << "  --offline         Skip GitHub update check and launch cached app\n"
        << "  --branch <name>   Track a specific GitHub branch (default: main)\n"
        << "  --version         Show installed commit SHA and app directory\n"
        << "  --help            Show this help message\n";
}

int wmain(int argc, wchar_t** argv) {
    SetConsoleOutputCP(CP_UTF8);
    SetConsoleCP(CP_UTF8);

    bool force_update = false;
    bool offline = false;
    bool show_version = false;
    std::wstring branch = DEFAULT_BRANCH;

    for (int i = 1; i < argc; ++i) {
        std::wstring arg = argv[i];
        if (arg == L"--help" || arg == L"-h") {
            print_help();
            return 0;
        } else if (arg == L"--update" || arg == L"-u") {
            force_update = true;
        } else if (arg == L"--offline") {
            offline = true;
        } else if (arg == L"--version" || arg == L"-v") {
            show_version = true;
        } else if (arg == L"--branch" && i + 1 < argc) {
            branch = argv[++i];
        } else {
            std::cerr << "Unknown flag: " << to_utf8(arg) << "\n";
            print_help();
            return 2;
        }
    }

    fs::path base_dir = get_local_app_data() / L"AgiliCLI";
    fs::path app_dir = base_dir / L"app";
    fs::path venv_dir = base_dir / L"venv";

    if (show_version) {
        std::string sha = trim_ascii(read_text_file(app_dir / L".version"));
        std::cout << "Installed SHA: " << (sha.empty() ? "(not installed)" : sha) << "\n";
        std::cout << "App directory: " << to_utf8(app_dir.wstring()) << "\n";
        return 0;
    }

    bool has_local = fs::exists(app_dir / L"main.py");
    std::string local_sha = trim_ascii(read_text_file(app_dir / L".version"));
    std::string remote_sha;

    if (!offline) {
        std::wstring sha_url =
            std::wstring(L"https://api.github.com/repos/") + DEFAULT_OWNER + L"/" + DEFAULT_REPO +
            L"/commits/" + branch;
        std::string raw_sha;
        if (http_get(sha_url, L"Accept: application/vnd.github.sha\r\n", &raw_sha, nullptr, 3500)) {
            remote_sha = trim_ascii(raw_sha);
        }
    }

    if (force_update || !has_local || (!offline && !remote_sha.empty() && remote_sha != local_sha)) {
        if (!update_from_github(app_dir, branch, remote_sha)) {
            if (!has_local) {
                std::cerr << "[AgiliCLI] Cannot launch without a local copy.\n";
                return 1;
            }
            std::cerr << "[AgiliCLI] Continuing with cached local version.\n";
        }
    }

    if (!ensure_venv_and_deps(app_dir, venv_dir)) {
        return 1;
    }

    ensure_api_key(app_dir);

    SetConsoleCtrlHandler(ignore_ctrl_in_parent, TRUE);
    fs::path venv_py = venv_dir / L"Scripts" / L"python.exe";
    fs::path entry = app_dir / L"main.py";
    std::wstring launch = L"\"" + venv_py.wstring() + L"\" -u \"" + entry.wstring() + L"\"";
    return run_process(launch, false);
}
