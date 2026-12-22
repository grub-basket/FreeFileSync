/*  FTP data-safety tests: a fake in-memory FTP server on 127.0.0.1 plus scenarios that run the engine build "ffs_headless" (built with FFS_BUILD_FTP=1) against it.
    The server copies the reply texts, listing formats and hiding rules of vsftpd and Pure-FTPd. No real server is contacted.

    Build:  clang++ -std=c++20 -O1 -g ftp_test.cpp -o <output dir>/ftp_test
    Run:    FFS_DRIVER=<...>/ffs_headless FFS_TEST_BASE=<..._claude-test-*> FFS_SANDBOX_LOCALHOST=1 ./run_sandboxed.sh <test folder> <output dir>/ftp_test [test names]
            VERBOSE=1 prints the engine output and the FTP commands of every run.
    Each test states the CORRECT behaviour, so it fails on an engine that has the bug. Exit code = number of failed tests.                                       */
#include <arpa/inet.h>
#include <netinet/in.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <unistd.h>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <functional>
#include <iostream>
#include <map>
#include <mutex>
#include <sstream>
#include <string>
#include <thread>
#include <vector>

namespace fs = std::filesystem;
using std::string;

//================================================= fake server =================================================
struct Node { bool isDir = false; string data; time_t mtime = 0; bool unreadable = false; /*directory without "r", but with "x"; file: no "r"*/ };

class FakeFtp
{
public:
    enum Style { vsftpd, pureftpd };

    explicit FakeFtp(Style style) : style_(style)
    {
        tree_["/"] = {.isDir = true};
        listener_ = listenLocal(port_);
        std::thread([this] { for (;;) { const int c = ::accept(listener_, nullptr, nullptr); if (c < 0) return; std::thread([this, c] { serve(c); }).detach(); } }).detach();
    }

    size_t maxLsFiles = 10000;    //Pure-FTPd: LimitRecursion
    bool forceDotFiles = false;   //vsftpd: force_dot_files
    int  timeZoneShiftSec = 0;    //LIST prints server-local time
    int  greetingDelayMs = 0;     //a server that answers slower than another one
    string greeting;              //customized welcome message
    bool hasMlsd = true;          //Pure-FTPd only
    string nameSeparator = " ";   //LIST: between time and name

    int port() const { return port_; }
    string url(const string& path) const { return "ftp://tester@127.0.0.1:" + std::to_string(port_) + path; }

    void mkdir(const string& p) { std::lock_guard l(m_); tree_[p] = {.isDir = true, .mtime = std::time(nullptr)}; }
    void put(const string& p, const string& data, time_t mtime = 0) { std::lock_guard l(m_); tree_[p] = {.data = data, .mtime = mtime ? mtime : std::time(nullptr)}; }
    void setUnreadable(const string& p) { std::lock_guard l(m_); tree_.at(p).unreadable = true; }
    bool exists(const string& p) { std::lock_guard l(m_); return tree_.contains(p); }
    string get(const string& p) { std::lock_guard l(m_); const auto it = tree_.find(p); return it == tree_.end() ? "<missing>" : it->second.data; }
    time_t mtime(const string& p) { std::lock_guard l(m_); return tree_.at(p).mtime; }
    std::vector<string> takeLog() { std::lock_guard l(m_); return std::exchange(log_, {}); }

private:
    static int listenLocal(int& port)
    {
        const int s = ::socket(AF_INET, SOCK_STREAM, 0);
        sockaddr_in a{}; a.sin_family = AF_INET; a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
        socklen_t len = sizeof(a);
        if (::bind(s, reinterpret_cast<sockaddr*>(&a), sizeof(a)) != 0 || ::listen(s, 50) != 0 || ::getsockname(s, reinterpret_cast<sockaddr*>(&a), &len) != 0)
        { std::perror("fake server: bind/listen (FFS_SANDBOX_LOCALHOST=1 missing?)"); std::exit(99); }
        port = ntohs(a.sin_port);
        return s;
    }
    static void sendAll(int s, const string& d) { for (size_t p = 0; p < d.size();) { const ssize_t n = ::send(s, d.data() + p, d.size() - p, 0); if (n <= 0) return; p += n; } }

    static string parentOf(const string& p) { const size_t q = p.rfind('/'); return q == 0 ? "/" : p.substr(0, q); }
    static string nameOf(const string& p) { return p.substr(p.rfind('/') + 1); }

    static string resolve(const string& cwd, const string& arg)
    {
        string full = arg.starts_with("/") ? arg : cwd + "/" + arg, out;
        std::istringstream is(full);
        for (string part; std::getline(is, part, '/');) if (!part.empty()) out += "/" + part;
        return out.empty() ? "/" : out;
    }

    struct Child { string name; Node node; };
    std::vector<Child> children(const string& dir)
    {
        std::vector<Child> out;
        for (const auto& [p, n] : tree_) if (p != "/" && parentOf(p) == dir) out.push_back({nameOf(p), n});
        return out;
    }

    string unixLine(const Child& c) const
    {
        const time_t t = c.node.mtime + timeZoneShiftSec;
        std::tm tm{}; ::gmtime_r(&t, &tm);
        char when[32]; std::strftime(when, sizeof(when), std::time(nullptr) - c.node.mtime > 180 * 24 * 3600 ? "%b %d  %Y" : "%b %d %H:%M", &tm);
        char head[128]; std::snprintf(head, sizeof(head), "%s %4d %-8d %-8d %8zu %s", c.node.isDir ? "drwxr-xr-x" : "-rw-r--r--", 1, 1000, 1000, c.node.data.size(), when);
        return head + nameSeparator + c.name + "\r\n";
    }
    static string mlsdLine(const Child& c)
    {
        std::tm tm{}; ::gmtime_r(&c.node.mtime, &tm);
        char when[32]; std::strftime(when, sizeof(when), "%Y%m%d%H%M%S", &tm);
        return string("type=") + (c.node.isDir ? "dir;sizd=4096" : "file;size=" + std::to_string(c.node.data.size())) + ";modify=" + when +
               ";UNIX.mode=0644;UNIX.uid=1000;UNIX.gid=1000;unique=" + std::to_string(std::hash<string>()(c.name) & 0xffffff) + "; " + c.name + "\r\n";
    }

    void serve(int ctrl)
    {
        string cwd = "/", rnfr, buf; int dataListener = -1;
        const bool pure = style_ == pureftpd;
        auto reply = [&](const string& s) { sendAll(ctrl, s + "\r\n"); };
        auto openData = [&] { const int d = ::accept(dataListener, nullptr, nullptr); ::close(dataListener); dataListener = -1; return d; };

        ::usleep(greetingDelayMs * 1000);
        reply("220 " + (!greeting.empty() ? greeting : pure ? "Welcome to Pure-FTPd" : "(vsFTPd 3.0.5)"));
        for (;;)
        {
            size_t eol;
            while ((eol = buf.find('\n')) == string::npos)
            {
                char tmp[4096]; const ssize_t n = ::recv(ctrl, tmp, sizeof(tmp), 0);
                if (n <= 0) { ::close(ctrl); return; }
                buf.append(tmp, n);
            }
            string line = buf.substr(0, eol); buf.erase(0, eol + 1);
            if (line.ends_with('\r')) line.pop_back();
            const size_t sp = line.find(' ');
            string cmd = line.substr(0, sp), arg = sp == string::npos ? "" : line.substr(sp + 1);
            for (char& c : cmd) c = static_cast<char>(std::toupper(c));
            const string path = resolve(cwd, arg);

            std::unique_lock l(m_);
            log_.push_back(line);
            auto it = tree_.find(path);
            const bool isFile = it != tree_.end() && !it->second.isDir, isDir = it != tree_.end() && it->second.isDir;
            const bool parentOk = tree_.contains(parentOf(path)) && tree_[parentOf(path)].isDir;

            if      (cmd == "USER") reply("331 Please specify the password.");
            else if (cmd == "PASS") reply("230 Login successful.");
            else if (cmd == "PWD")  reply("257 \"" + cwd + "\" is the current directory");
            else if (cmd == "SYST") reply("215 UNIX Type: L8");
            else if (cmd == "NOOP") reply("200 NOOP ok.");
            else if (cmd == "TYPE") reply("200 Switching to Binary mode.");
            else if (cmd == "OPTS") reply(pure ? "504 Unknown command" : "200 Always in UTF8 mode.");
            else if (cmd == "FEAT") reply(pure && !hasMlsd ? "211-Extensions supported:\r\n MDTM\r\n SIZE\r\n MFMT\r\n UTF8\r\n EPSV\r\n211 End." : pure ? "211-Extensions supported:\r\n EPRT\r\n IDLE\r\n MDTM\r\n SIZE\r\n MFMT\r\n REST STREAM\r\n MLST type*;size*;sizd*;modify*;UNIX.mode*;UNIX.uid*;UNIX.gid*;unique*;\r\n MLSD\r\n TVFS\r\n UTF8\r\n EPSV\r\n211 End."
                                                    : "211-Features:\r\n EPRT\r\n EPSV\r\n MDTM\r\n PASV\r\n REST STREAM\r\n SIZE\r\n TVFS\r\n211 End");
            else if (cmd == "STAT" && arg.empty()) reply(pure ? "211 http://www.pureftpd.org/" : "211-FTP server status:\r\n     Connected to 127.0.0.1\r\n     vsFTPd 3.0.5 - secure, fast, stable\r\n211 End of status");
            else if (cmd == "QUIT") { reply("221 Goodbye."); ::close(ctrl); return; }
            else if (cmd == "CWD")  { if (isDir) { cwd = path; reply("250 Directory successfully changed."); } else reply("550 Failed to change directory."); }
            else if (cmd == "EPSV") { int port = 0; if (dataListener >= 0) ::close(dataListener); dataListener = listenLocal(port); reply("229 Entering Extended Passive Mode (|||" + std::to_string(port) + "|)"); }
            else if (cmd == "LIST" || (cmd == "MLSD" && pure && hasMlsd))
            {
                const bool all = arg == "-a" || arg == "-la" || arg == "-al";
                const string dir = arg.empty() || all ? cwd : path;
                const auto itDir = tree_.find(dir);
                if (itDir == tree_.end()) { reply("550 Can't check for file existence"); continue; }
                const bool failOpen = itDir->second.unreadable;
                if (pure && failOpen && cmd == "MLSD") { reply("550 Can't check for file existence"); continue; } //src/ls.c domlsd()

                string out; size_t matches = 0;
                if (cmd == "MLSD") for (const char* s : {".", ".."}) { out += string("type=") + (s[1] ? "pdir" : "cdir") + ";sizd=4096;modify=20240101000000; " + s + "\r\n"; ++matches; }
                else if (all && !failOpen) for (const char* s : {".", ".."}) out += unixLine({s, {.isDir = true, .mtime = std::time(nullptr)}});
                if (!failOpen)
                    for (const Child& c : children(dir))
                    {
                        if (cmd == "LIST" && c.name.starts_with(".") && !all && !forceDotFiles) continue; //vsftpd ls.c vsf_ls_populate_dir_list()
                        if (pure && matches >= maxLsFiles) break;
                        out += cmd == "MLSD" ? mlsdLine(c) : unixLine(c); ++matches;
                    }
                reply(pure ? "150 Accepted data connection" : "150 Here comes the directory listing.");
                l.unlock();
                const int d = openData(); sendAll(d, out); ::close(d);
                if (pure) //src/ls.c + messages_en.h
                {
                    if (failOpen) reply("226-Sorry, we were unable to read [.]");
                    reply(matches >= maxLsFiles ? "226 Output truncated to " + std::to_string(matches) + " matches" : "226 " + std::to_string(matches) + " matches total");
                }
                else reply(failOpen ? "226 Transfer done (but failed to open directory)." : "226 Directory send OK."); //postlogin.c handle_dir_common()
            }
            else if (cmd == "RETR")
            {
                if (!isFile || it->second.unreadable) { reply("550 Failed to open file."); continue; }
                const string content = it->second.data;
                reply("150 Opening BINARY mode data connection."); l.unlock();
                const int d = openData(); sendAll(d, content); ::close(d); reply("226 Transfer complete.");
            }
            else if (cmd == "STOR")
            {
                if (!parentOk || isDir) { reply("553 Could not create file."); continue; }
                reply("150 Ok to send data."); l.unlock();
                const int d = openData(); string content; char tmp[65536];
                for (ssize_t n; (n = ::recv(d, tmp, sizeof(tmp), 0)) > 0;) content.append(tmp, n);
                ::close(d);
                l.lock(); tree_[path] = {.data = content, .mtime = std::time(nullptr)}; l.unlock();
                reply("226 Transfer complete.");
            }
            else if (cmd == "DELE") { if (isFile) { tree_.erase(it); reply("250 Delete operation successful."); } else reply("550 Delete operation failed."); }
            else if (cmd == "MKD")  { if (it != tree_.end() || !parentOk) reply("550 Create directory operation failed."); else { tree_[path] = {.isDir = true, .mtime = std::time(nullptr)}; reply("257 \"" + path + "\" created"); } }
            else if (cmd == "RMD")  { if (isDir && children(path).empty()) { tree_.erase(it); reply("250 Remove directory operation successful."); } else reply("550 Remove directory operation failed."); }
            else if (cmd == "SIZE") { if (isFile) reply("213 " + std::to_string(it->second.data.size())); else reply("550 Could not get file size."); }
            else if (cmd == "RNFR") { if (it != tree_.end()) { rnfr = path; reply("350 Ready for RNTO."); } else reply("550 RNFR command failed."); }
            else if (cmd == "RNTO")
            {
                if (rnfr.empty() || !parentOk || isDir) { reply("550 Rename failed."); continue; }
                std::map<string, Node> moved;
                for (const auto& [p, n] : tree_) if (p == rnfr || p.starts_with(rnfr + "/")) moved[path + p.substr(rnfr.size())] = n;
                std::erase_if(tree_, [&](const auto& x) { return x.first == rnfr || x.first.starts_with(rnfr + "/"); });
                for (auto& [p, n] : moved) tree_[p] = n; //overwrites, like rename() on Linux
                rnfr.clear(); reply("250 Rename successful.");
            }
            else if (cmd == "MFMT" && pure)
            {
                const string file = resolve(cwd, arg.substr(arg.find(' ') + 1)); std::tm tm{};
                if (!tree_.contains(file) || !::strptime(arg.substr(0, 14).c_str(), "%Y%m%d%H%M%S", &tm)) { reply("550 MFMT failed"); continue; }
                tree_[file].mtime = ::timegm(&tm); reply("213 UTIME OK");
            }
            else reply("500 Unknown command.");
        }
    }

    const Style style_;
    int port_ = 0, listener_ = -1;
    std::mutex m_;
    std::map<string, Node> tree_;
    std::vector<string> log_;
};

//================================================= scenario helper =================================================
struct Result { string out; bool has(const string& s) const { return out.find(s) != string::npos; } };

struct Scenario
{
    fs::path root, local;
    explicit Scenario(const string& name)
    {
        const char* base = std::getenv("FFS_TEST_BASE");
        if (!base || !std::strstr(base, "_claude-test-")) { std::cerr << "FFS_TEST_BASE must be a _claude-test-* folder\n"; std::exit(64); }
        for (int n = 0; fs::exists(root = fs::path(base) / ("ftp-" + name + "-" + std::to_string(n))); ++n) ;
        local = root / "local";
        fs::create_directories(local); fs::create_directories(root / "trash");
    }
    void write(const string& rel, const string& data) const { fs::create_directories((local / rel).parent_path()); std::ofstream(local / rel, std::ios::binary) << data; }
    string read(const string& rel) const { std::ifstream f(local / rel, std::ios::binary); if (!f) return "<missing>"; std::stringstream s; s << f.rdbuf(); return s.str(); }
    bool exists(const string& rel) const { return fs::exists(local / rel); }

    Result run(std::vector<string> args) const
    {
        const char* driver = std::getenv("FFS_DRIVER");
        if (!driver) { std::cerr << "FFS_DRIVER is not set\n"; std::exit(64); }
        int fd[2]; if (::pipe(fd) != 0) std::exit(99);
        args.insert(args.begin(), driver);
        std::vector<char*> argv; for (string& a : args) argv.push_back(a.data()); argv.push_back(nullptr);
        const string trash = root / "trash", rootStr = root;
        const pid_t pid = ::fork();
        if (pid == 0)
        {
            ::setenv("FFS_TEST_TRASH", trash.c_str(), 1); ::setenv("FFS_TEST_ROOT", rootStr.c_str(), 1);
            ::dup2(fd[1], 1); ::dup2(fd[1], 2); ::close(fd[0]); ::alarm(60);
            ::execv(driver, argv.data()); ::_exit(127);
        }
        ::close(fd[1]);
        Result r; char tmp[4096]; for (ssize_t n; (n = ::read(fd[0], tmp, sizeof(tmp))) > 0;) r.out.append(tmp, n);
        ::close(fd[0]); int status = 0; ::waitpid(pid, &status, 0);
        if (!WIFEXITED(status)) r.out += "\nENGINE ENDED BY SIGNAL " + std::to_string(WTERMSIG(status)) + "\n";
        if (std::getenv("VERBOSE")) std::cout << "---- engine\n" << r.out;
        return r;
    }
    Result twoWay(const FakeFtp& s, std::vector<string> more = {}) const { return go("twoway", local, s.url("/base"), more); }
    Result mirrorFromFtp(const FakeFtp& s, std::vector<string> more = {}) const { return go("mirror", s.url("/base"), local, more); }
    Result updateToFtp(const FakeFtp& s, std::vector<string> more = {}) const { return go("update", local, s.url("/base"), more); }

private:
    Result go(const string& variant, const string& l, const string& r, std::vector<string> more) const
    {
        std::vector<string> a{"left=" + l, "right=" + r, "variant=" + variant, "cmp=size", "delete=permanent"};
        a.insert(a.end(), more.begin(), more.end());
        return run(a);
    }
};

struct Failed { string msg; };
void expect(bool cond, const string& msg, const Result& r = {}) { if (!cond) throw Failed{msg + (r.out.empty() ? "" : "\n" + r.out)}; }

void dumpLog(FakeFtp& s) { if (std::getenv("VERBOSE")) { std::cout << "---- ftp commands\n"; for (const string& l : s.takeLog()) std::cout << "  " << l << "\n"; } }

std::map<string, std::function<void()>> tests;
struct Reg { Reg(const char* n, std::function<void()> f) { tests[n] = std::move(f); } };
#define TEST(name) void name(); Reg reg_##name(#name, name); void name()

//================================================= ftp-sftp-1 =================================================
TEST(vsftpd_unreadable_folder_is_an_error_mirror)
{
    Scenario s("unreadable-mirror"); FakeFtp ftp(FakeFtp::vsftpd);
    ftp.mkdir("/base"); ftp.mkdir("/base/sub"); ftp.put("/base/a.txt", "a"); ftp.put("/base/sub/x.txt", "x"); ftp.setUnreadable("/base/sub");
    s.write("a.txt", "a"); s.write("sub/x.txt", "x");
    const Result r = s.mirrorFromFtp(ftp); dumpLog(ftp);
    expect(s.read("sub/x.txt") == "x", "local copy of an unreadable server folder was deleted", r);
    expect(r.has("ERROR"), "no error was reported", r);
}
TEST(vsftpd_unreadable_folder_is_an_error_twoway)
{
    Scenario s("unreadable-twoway"); FakeFtp ftp(FakeFtp::vsftpd);
    ftp.mkdir("/base");
    for (int i = 0; i < 5; ++i) s.write("a" + std::to_string(i) + ".txt", "a");
    s.write("sub/x.txt", "x");
    s.twoWay(ftp); expect(ftp.get("/base/sub/x.txt") == "x", "setup: first sync failed");
    ftp.setUnreadable("/base/sub");
    const Result r = s.twoWay(ftp); dumpLog(ftp);
    expect(s.read("sub/x.txt") == "x", "local original was deleted although it still exists on the server", r);
    expect(r.has("ERROR"), "no error was reported", r);
}
TEST(vsftpd_empty_folder_is_no_error) //guard against a fix that is too strict
{
    Scenario s("empty"); FakeFtp ftp(FakeFtp::vsftpd);
    ftp.mkdir("/base"); ftp.mkdir("/base/sub"); ftp.put("/base/a.txt", "a");
    const Result r = s.mirrorFromFtp(ftp); dumpLog(ftp);
    expect(!r.has("ERROR") && fs::is_directory(s.local / "sub") && s.read("a.txt") == "a", "an empty folder must sync without error", r);
}

TEST(base_folder_below_unreadable_parent) //common on shared hosts: /home has mode 0711
{
    Scenario s("unreadable-parent"); FakeFtp ftp(FakeFtp::vsftpd);
    ftp.mkdir("/base"); ftp.put("/base/a.txt", "a"); ftp.setUnreadable("/"); s.write("a.txt", "a"); s.write("b.txt", "b");
    const Result r = s.mirrorFromFtp(ftp); dumpLog(ftp);
    expect(s.exists("a.txt") && s.exists("b.txt"), "local files were deleted", r);
    expect(!r.has("do not yet exist"), "an existing base folder is reported as not existing", r);
}
TEST(pureftpd_unreadable_folder_without_mlsd_is_an_error)
{
    Scenario s("unreadable-pure"); FakeFtp ftp(FakeFtp::pureftpd); ftp.hasMlsd = false;
    ftp.mkdir("/base"); ftp.mkdir("/base/sub"); ftp.put("/base/a.txt", "a"); ftp.put("/base/sub/x.txt", "x"); ftp.setUnreadable("/base/sub");
    s.write("a.txt", "a"); s.write("sub/x.txt", "x");
    const Result r = s.mirrorFromFtp(ftp); dumpLog(ftp);
    expect(s.read("sub/x.txt") == "x", "local copy of an unreadable server folder was deleted", r);
    expect(r.has("ERROR"), "no error was reported", r);
}

//================================================= ftp-sftp-2 =================================================
TEST(pureftpd_truncated_listing_is_an_error_mirror)
{
    Scenario s("truncated-mirror"); FakeFtp ftp(FakeFtp::pureftpd);
    ftp.mkdir("/base"); ftp.maxLsFiles = 20;
    for (int i = 10; i < 40; ++i) { const string n = "f" + std::to_string(i) + ".txt"; ftp.put("/base/" + n, "x"); s.write(n, "x"); }
    const Result r = s.mirrorFromFtp(ftp); dumpLog(ftp);
    expect(s.exists("f39.txt"), "local files beyond the listing limit were deleted", r);
    expect(r.has("ERROR"), "no error was reported", r);
}
TEST(pureftpd_truncated_listing_is_an_error_twoway)
{
    Scenario s("truncated-twoway"); FakeFtp ftp(FakeFtp::pureftpd);
    ftp.mkdir("/base");
    for (int i = 10; i < 40; ++i) s.write("f" + std::to_string(i) + ".txt", "x");
    s.twoWay(ftp); expect(ftp.exists("/base/f39.txt"), "setup: first sync failed");
    ftp.maxLsFiles = 20;
    const Result r = s.twoWay(ftp); dumpLog(ftp);
    expect(s.exists("f39.txt"), "local originals beyond the listing limit were deleted", r);
    expect(r.has("ERROR"), "no error was reported", r);
}
TEST(base_folder_is_found_in_truncated_parent) //guard: works today and must stay working after a fix
{
    Scenario s("truncated-parent"); FakeFtp ftp(FakeFtp::pureftpd);
    ftp.maxLsFiles = 20; ftp.mkdir("/base"); ftp.put("/base/a.txt", "a");
    for (int i = 10; i < 50; ++i) ftp.mkdir("/other" + std::to_string(i)); //"/base" sorts first => is part of the truncated listing
    const Result r = s.mirrorFromFtp(ftp); dumpLog(ftp);
    expect(s.read("a.txt") == "a", "the base folder is in the truncated listing, so the sync should work", r);
}
TEST(base_folder_beyond_listing_limit_is_not_reported_as_missing)
{
    Scenario s("truncated-parent-miss"); FakeFtp ftp(FakeFtp::pureftpd);
    ftp.maxLsFiles = 20; ftp.mkdir("/base"); ftp.put("/base/a.txt", "a"); s.write("b.txt", "b");
    for (int i = 10; i < 50; ++i) ftp.mkdir("/a" + std::to_string(i)); //all sort before "/base"
    const Result r = s.mirrorFromFtp(ftp); dumpLog(ftp);
    expect(s.exists("b.txt") && r.has("Output truncated to") && !r.has("do not yet exist"), "the listing limit should be reported", r);
}

//================================================= ftp-sftp-3 =================================================
TEST(vsftpd_hidden_dotfiles_are_not_deleted_twoway)
{
    Scenario s("dotfiles"); FakeFtp ftp(FakeFtp::vsftpd);
    ftp.mkdir("/base");
    s.write("a.txt", "a"); s.write(".env", "secret"); s.write(".git/config", "cfg");
    s.twoWay(ftp); expect(ftp.get("/base/.env") == "secret" && ftp.get("/base/.git/config") == "cfg", "setup: first sync failed");
    const Result r = s.twoWay(ftp); dumpLog(ftp);
    expect(s.read(".env") == "secret" && s.read(".git/config") == "cfg", "local dotfiles were deleted although they still exist on the server", r);
}
TEST(vsftpd_hidden_dotfiles_are_not_deleted_twoway_by_time)
{
    Scenario s("dotfiles-time"); FakeFtp ftp(FakeFtp::vsftpd);
    ftp.mkdir("/base");
    s.write("a.txt", "a"); s.write(".env", "secret");
    s.twoWay(ftp, {"cmp=time"}); expect(ftp.get("/base/.env") == "secret", "setup: first sync failed");
    const Result r = s.twoWay(ftp, {"cmp=time"}); dumpLog(ftp);
    expect(s.read(".env") == "secret", "local dotfile was deleted although it still exists on the server", r);
}
TEST(list_parameters_are_sent_to_vsftpd_only) //guard: other servers may take "-a" for a file name
{
    Scenario s("list-param"); FakeFtp ftp(FakeFtp::vsftpd); ftp.greeting = "Welcome";
    ftp.mkdir("/base"); ftp.put("/base/a.txt", "a");
    const Result r = s.mirrorFromFtp(ftp);
    bool plain = false; for (const string& l : ftp.takeLog()) { expect(!l.starts_with("LIST "), "unknown server received: " + l, r); if (l == "LIST") plain = true; }
    expect(plain && s.read("a.txt") == "a" && !r.has("ERROR"), "the sync should work with a plain LIST", r);
}

//================================================= ftp-sftp-4 =================================================
TEST(leading_space_folder_twoway)
{
    Scenario s("space-dir"); FakeFtp ftp(FakeFtp::vsftpd);
    ftp.mkdir("/base"); s.write(" Archive/x.txt", "x"); s.write("a.txt", "a");
    s.twoWay(ftp); expect(ftp.get("/base/ Archive/x.txt") == "x", "setup: first sync failed");
    const Result r = s.twoWay(ftp); dumpLog(ftp);
    expect(s.read(" Archive/x.txt") == "x", "local folder with a leading space was deleted or renamed", r);
    expect(!r.has("ERROR"), "the folder is reported as an error", r);
}
TEST(leading_space_file_twoway)
{
    Scenario s("space-file"); FakeFtp ftp(FakeFtp::vsftpd);
    ftp.mkdir("/base"); s.write(" a.txt", "a"); s.write("b.txt", "b");
    s.twoWay(ftp); expect(ftp.get("/base/ a.txt") == "a", "setup: first sync failed");
    const Result r = s.twoWay(ftp); dumpLog(ftp);
    expect(s.read(" a.txt") == "a", "local file with a leading space was deleted or renamed", r);
}
TEST(names_that_differ_only_in_leading_space_twoway)
{
    Scenario s("space-both"); FakeFtp ftp(FakeFtp::vsftpd);
    ftp.mkdir("/base"); s.write(" a.txt", "one"); s.write("a.txt", "two"); s.write("b.txt", "b");
    s.twoWay(ftp); expect(ftp.get("/base/ a.txt") == "one" && ftp.get("/base/a.txt") == "two", "setup: first sync failed");
    const Result r = s.twoWay(ftp); dumpLog(ftp);
    expect(s.read(" a.txt") == "one" && s.read("a.txt") == "two", "one of the two local files was deleted or changed", r);
    expect(ftp.get("/base/ a.txt") == "one" && ftp.get("/base/a.txt") == "two", "one of the two server files was deleted or changed", r);
}

TEST(names_that_differ_only_in_leading_space_from_ftp)
{
    Scenario s("space-both-ftp"); FakeFtp ftp(FakeFtp::vsftpd);
    ftp.mkdir("/base"); ftp.put("/base/ a.txt", "one"); ftp.put("/base/a.txt", "three");
    const Result r = s.mirrorFromFtp(ftp); dumpLog(ftp);
    expect(s.read(" a.txt") == "one" && s.read("a.txt") == "three", "a server file is silently missing in the copy", r);
}
TEST(file_named_blank_dot_is_not_lost)
{
    Scenario s("space-dot"); FakeFtp ftp(FakeFtp::vsftpd);
    ftp.mkdir("/base"); ftp.put("/base/ ..", "x"); ftp.put("/base/a.txt", "a");
    const Result r = s.mirrorFromFtp(ftp); dumpLog(ftp);
    expect(s.read(" ..") == "x" && s.read("a.txt") == "a", "a server file is silently missing in the copy", r);
}
TEST(server_that_pads_names_still_works) //guard: more than one blank between time and name
{
    Scenario s("space-pad"); FakeFtp ftp(FakeFtp::vsftpd); ftp.greeting = "Welcome"; ftp.nameSeparator = "    ";
    ftp.mkdir("/base"); ftp.put("/base/a.txt", "a"); ftp.put("/base/ b.txt", "b");
    const Result r = s.mirrorFromFtp(ftp); dumpLog(ftp);
    expect(s.read("a.txt") == "a" && s.read(" b.txt") == "b" && !r.has("ERROR"), "wrong names", r);
}

//================================================= ftp-sftp-5 =================================================
TEST(line_break_after_extension_does_not_overwrite_other_file)
{
    Scenario s("newline-rnto"); FakeFtp ftp(FakeFtp::pureftpd);
    ftp.mkdir("/base"); ftp.put("/base/report.txt", "server original");
    s.write("report.txt\nold", "local");
    const Result r = s.updateToFtp(ftp); dumpLog(ftp);
    expect(ftp.get("/base/report.txt") == "server original", "an unrelated server file was overwritten", r);
}
TEST(line_break_in_name_does_not_delete_other_file)
{
    Scenario s("newline-dele"); FakeFtp ftp(FakeFtp::pureftpd);
    ftp.mkdir("/base"); ftp.put("/base/report", "server original");
    s.write("report\nfinal.txt", "local");
    const Result r = s.updateToFtp(ftp); dumpLog(ftp);
    expect(ftp.get("/base/report") == "server original", "an unrelated server file was deleted", r);
}
TEST(trailing_line_break_does_not_overwrite_other_file) //"report.txt" exists on both sides => "report.txt<LF>" is a new file
{
    Scenario s("newline-trailing"); FakeFtp ftp(FakeFtp::pureftpd);
    ftp.mkdir("/base"); ftp.put("/base/report.txt", "server original");
    s.write("report.txt", "server original"); s.write("report.txt\n", "local");
    const Result r = s.updateToFtp(ftp); dumpLog(ftp);
    expect(ftp.get("/base/report.txt") == "server original", "an unrelated server file was overwritten", r);
}
TEST(folder_with_line_break)
{
    Scenario s("newline-mkd"); FakeFtp ftp(FakeFtp::pureftpd);
    ftp.mkdir("/base"); s.write("dir\nnew/x.txt", "x");
    const Result r = s.updateToFtp(ftp); dumpLog(ftp);
    expect(!ftp.exists("/base/dir"), "a folder with a cut-off name was created", r);
}

//================================================= ftp-sftp-6 =================================================
//FTP features are looked up when a connection is used for the first time. "|pwprompt" connects *before* that: with a delayed greeting
//the features of the other server are already known when the slow server's are needed
TEST(two_servers_on_one_host_old_server_answers_first)
{
    Scenario s("ports-old-first"); FakeFtp oldFtp(FakeFtp::vsftpd), newFtp(FakeFtp::pureftpd);
    newFtp.greetingDelayMs = 500; newFtp.timeZoneShiftSec = -5 * 3600; const time_t t = 1700000033;
    for (FakeFtp* f : {&oldFtp, &newFtp}) { f->mkdir("/base"); f->put("/base/a.txt", "a", t); f->put("/base/.b", "b", t); }
    fs::create_directories(s.root / "one"); fs::create_directories(s.root / "two");
    const Result r = s.run({"left=" + oldFtp.url("/base"), "right=" + (s.root / "one").string(), "left2=" + newFtp.url("/base") + "|pwprompt", "right2=" + (s.root / "two").string(), "variant=mirror"});
    bool mlsd = false; for (const string& l : newFtp.takeLog()) if (l.starts_with("MLSD")) mlsd = true;
    dumpLog(oldFtp);
    expect(mlsd, "the server with MLSD support was read with LIST", r);
    expect(fs::exists(s.root / "two/.b"), "a file on the second server was missed", r);
}
TEST(two_servers_on_one_host_new_server_answers_first)
{
    Scenario s("ports-new-first"); FakeFtp oldFtp(FakeFtp::vsftpd), newFtp(FakeFtp::pureftpd);
    oldFtp.greetingDelayMs = 500;
    for (FakeFtp* f : {&oldFtp, &newFtp}) { f->mkdir("/base"); f->put("/base/a.txt", "a", 1700000000); }
    fs::create_directories(s.root / "one"); fs::create_directories(s.root / "two");
    const Result r = s.run({"left=" + newFtp.url("/base"), "right=" + (s.root / "one").string(), "left2=" + oldFtp.url("/base") + "|pwprompt", "right2=" + (s.root / "two").string(), "variant=mirror"});
    dumpLog(oldFtp);
    expect(fs::exists(s.root / "one/a.txt") && fs::exists(s.root / "two/a.txt"), "one of the servers could not be read", r);
}

//================================= overwrite without temporary file (failsafe=0) =================================
//the start of the source is read before the old target is deleted
TEST(unreadable_source_keeps_old_target)
{
    Scenario s("read-first"); FakeFtp ftp(FakeFtp::vsftpd);
    ftp.mkdir("/base"); ftp.put("/base/a.txt", "new version"); ftp.put("/base/b.txt", "new version"); ftp.setUnreadable("/base/a.txt");
    s.write("a.txt", "old"); s.write("b.txt", "old");
    const Result r = s.mirrorFromFtp(ftp, {"failsafe=0"}); dumpLog(ftp);
    expect(r.has("errors=1") && s.read("a.txt") == "old", "the old version was deleted although the server file can't be read", r);
    expect(s.read("b.txt") == "new version", "the other file should be updated", r);
}
TEST(aborted_download_does_not_disturb_next_command) //big files are not read to the end by that check
{
    const string big(20'000'000, 'x'), big2(5'000'000, 'y');
    for (const bool toFtp : {false, true})
    {
        Scenario s("read-abort"); FakeFtp ftp(FakeFtp::vsftpd);
        ftp.mkdir("/base"); ftp.mkdir("/target");
        const std::map<string, string> files{{"a.bin", big}, {"b.bin", big2}, {"c.txt", "new version"}, {"d.txt", ""}, {"e.bin", big}};
        for (const auto& [name, data] : files) { ftp.put("/base/" + name, data); ftp.put("/target/" + name, "old"); s.write(name, "old"); }
        const Result r = toFtp ? s.run({"left=" + ftp.url("/base"), "right=" + ftp.url("/target"), "variant=mirror", "cmp=size", "delete=permanent", "failsafe=0"}) :
                         s.mirrorFromFtp(ftp, {"failsafe=0"});
        int logins = 0, downloads = 0;
        for (const string& l : ftp.takeLog()) { logins += l.starts_with("USER"); downloads += l.starts_with("RETR"); }
        std::cout << "        logins=" << logins << " downloads=" << downloads << std::endl;
        expect(r.has("errors=0"), "sync failed", r);
        expect(r.has(" bytes=45000011/45000011"), "bytes were counted twice", r);
        for (const auto& [name, data] : files) expect((toFtp ? ftp.get("/target/" + name) : s.read(name)) == data, "wrong content: " + name, r);
    }
}

int main(int argc, char* argv[])
{
    ::signal(SIGPIPE, SIG_IGN);
    int failed = 0;
    for (const auto& [name, fun] : tests)
    {
        bool wanted = argc < 2; for (int i = 1; i < argc; ++i) if (name.starts_with(argv[i])) wanted = true;
        if (!wanted) continue;
        try { fun(); std::cout << "ok      " << name << std::endl; }
        catch (const Failed& e) { ++failed; std::cout << "FAILED  " << name << ": " << e.msg << std::endl; }
    }
    std::cout << failed << " failed" << std::endl;
    std::cout.flush(); ::_exit(failed); //server threads are still running
}
