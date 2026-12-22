/*  Test of RealTimeSync/monitor.cpp without GUI and inotify: the real rts::monitorDirectories() with a fake DirWatcher.
    The fake compares snapshots of the folder tree; like inotify it reports only what happens while the DirWatcher object exists.

    monitor_test <empty test folder> <test name>
      retry-after-failure     a command that fails once must run again without a new change (monitor.h: "automatically retries after return!")
      retry-keeps-change      ... and still get the changed path (%change_path%)
      no-stale-change         ... but a later change is reported with its own path
      initial-run-fails       same for the initial run after the start of RealTimeSync
      permanent-failure       a command that always fails: started again, but with growing pauses
      new-change-after-failures   a new change is synced after the normal delay, not after the grown pause
      retry-button            the user presses "Retry": the command must run right now, whatever the pause is
      cancelled               exit code 3: stopped by the user, or by FreeFileSync at the first error: started again, but not before 10 minutes, then with growing pauses
      cancelled-retry-button  ... except if the user presses "Retry"
      cancelled-new-change    ... or if there is a new change: synced after the normal delay; the pauses start again with 10 minutes
      no-self-trigger         a successful command that writes into the watched folder must not be started again by its own changes
      change-during-error     a change made by the user while the error is shown (15 seconds in RealTimeSync): not covered by the manual
      change-during-command   NOT part of "all": a change made while the command runs is a documented limitation, see the manual page "RealTimeSync"
      all                     every test except the last one, each in its own subfolder
    Exit code: 0 correct behaviour, 1 bug, 3 test setup failed

    The pauses are the real ones, but the "cancelled" tests don't wait for them: monitor.cpp gets a clock that is put forward while nothing happens.

    Build after build.sh <out> (from the root of the checkout; reuses its object files):
      clang++ -std=c++26 -O1 -g -DNDEBUG -include tests/headless/macos_shim/shim.h -include zen/i18n.h -DWXINTL_NO_GETTEXT_MACRO -DZEN_HEADLESS_TEST -Wno-everything \
        -Itests/headless/macos_shim -I. -IzenXml -I/opt/homebrew/include/glib-2.0 -I/opt/homebrew/lib/glib-2.0/include -I/opt/homebrew/include \
        tests/headless/monitor_test.cpp <out>/obj/zen_*.o <out>/obj/stubs.cpp.o <out>/obj/FreeFileSync_Source_afs_*.o \
        -L/opt/homebrew/lib -lglib-2.0 -lgobject-2.0 -lgio-2.0 -lz -o <out>/monitor_test                                      */
#include <zen/file_access.h>
#include <zen/dir_watcher.h>
#include <zen/thread.h>
#include <zen/resolve_path.h>
#include <FreeFileSync/Source/RealTimeSync/monitor.h>

namespace std::chrono
{
struct test_clock //std::chrono::steady_clock + skipped time
{
    using time_point = steady_clock::time_point;
    static time_point now() { return steady_clock::now() + skipped; }
    static inline seconds skipped{0};
};
}
#define steady_clock test_clock //only for monitor.cpp: all headers it needs are already included
#include <FreeFileSync/Source/RealTimeSync/monitor.cpp> //includes its anonymous namespace
#undef steady_clock

#include <filesystem>
#include <fstream>
#include <iostream>

namespace fs = std::filesystem;
using namespace std::chrono;

namespace
{
using Snapshot = std::map<std::string, std::pair<fs::file_time_type, uintmax_t>>;

Snapshot takeSnapshot(const std::string& dir)
{
    Snapshot s;
    for (const auto& e : fs::recursive_directory_iterator(dir))
        s[e.path().string()] = {e.last_write_time(), e.is_regular_file() ? e.file_size() : 0};
    return s;
}
}

struct zen::DirWatcher::Impl { Snapshot last; };

zen::DirWatcher::DirWatcher(const Zstring& dirPath) : baseDirPath_(dirPath), pimpl_(std::make_unique<Impl>()) { pimpl_->last = takeSnapshot(dirPath.c_str()); }
zen::DirWatcher::~DirWatcher() {}

std::vector<zen::DirWatcher::Change> zen::DirWatcher::fetchChanges(const std::function<void()>&, std::chrono::milliseconds)
{
    std::vector<Change> out;
    Snapshot cur;
    try { cur = takeSnapshot(baseDirPath_.c_str()); }
    catch (const fs::filesystem_error&) { throw FileError(L"watched folder is gone"); }
    for (const auto& [path, info] : cur)
        if (const auto it = pimpl_->last.find(path); it == pimpl_->last.end()) out.push_back({ChangeType::create, Zstring(path.c_str())});
        else if (it->second != info)                                           out.push_back({ChangeType::update, Zstring(path.c_str())});
    for (const auto& [path, info] : pimpl_->last)
        if (!cur.contains(path)) out.push_back({ChangeType::remove, Zstring(path.c_str())});
    pimpl_->last = std::move(cur);
    return out;
}


namespace
{
int runTest(const std::string& dir, const std::string& name)
{
    std::cout << name << std::endl;
    const auto t0 = test_clock::now();
    const auto t0Real = steady_clock::now();
    auto log = [&](const std::string& s) { std::cout << "  " << duration_cast<milliseconds>(test_clock::now() - t0).count() << " ms  " << s << std::endl; };
    auto save = [&](const std::string& file) { std::ofstream(dir + "/" + file, std::ios::app) << "x"; log("user writes " + file); };

    struct TestOver {};
    struct Run { std::string path; steady_clock::time_point time; };
    std::vector<Run> runs; //command starts; first one: initial run after the start of RealTimeSync
    std::vector<steady_clock::time_point> errors; //when reportError() returned
    bool changed = false, changed2 = false;
    auto lastEvent = test_clock::now();

    const bool cancelled  = name.starts_with("cancelled");
    const bool initial    = name == "initial-run-fails";
    const bool permanent  = name == "permanent-failure" || name == "new-change-after-failures" || name == "retry-button";
    const bool firstFails = name.starts_with("retry") || name == "change-during-error" || name == "no-stale-change" || cancelled;
    const bool alwaysCancelled = cancelled && name != "cancelled-retry-button";
    const size_t errorsMax = name == "cancelled" ? 6 : 4; //if alwaysCancelled
    const seconds observe(alwaysCancelled ? 7200 : permanent ? 20 : 6); //longer than the first grown pause

    auto command = [&](const Zstring& path, const std::wstring& action)
    {
        runs.push_back({path.c_str(), test_clock::now()});
        lastEvent = test_clock::now();
        log("command started, change_path=\"" + runs.back().path + "\"");
        if (runs.size() == 1)
        {
            if (initial) throw zen::FileError(L"command failed");
            return;
        }
        if (name == "no-self-trigger") std::ofstream(dir + "/written-by-command", std::ios::app) << "x";
        std::this_thread::sleep_for(milliseconds(300));
        if (name == "change-during-command" && runs.size() == 2) save("second.txt");
        std::this_thread::sleep_for(milliseconds(300));
        if (alwaysCancelled || (cancelled && runs.size() == 2)) throw rts::ErrorCommandCancelled(L"command stopped");
        if (permanent || (firstFails && runs.size() == 2)) throw zen::FileError(L"command failed"); //same as tray_menu.cpp for exit code != 0
    };
    auto uiUpdate = [&](const Zstring* missingFolder)
    {
        const auto now = test_clock::now();
        if (runs.size() == 1 && !changed && !initial && now > lastEvent + seconds(1)) { changed = true; save("first.txt"); }

        if ((name == "new-change-after-failures" || name == "cancelled-new-change") && errors.size() == 2 && !changed2 && now > errors.back() + seconds(1)) { changed2 = true; save("second.txt"); }

        const bool waitForNewChange = name == "cancelled-new-change" && errors.size() == 2;
        if (alwaysCancelled && !errors.empty() && !waitForNewChange) test_clock::skipped += seconds(10);
        if (alwaysCancelled && errors.size() == errorsMax) throw TestOver();

        if (name == "no-stale-change" && runs.size() == 3 && !changed2 && now > lastEvent + milliseconds(1500))
        {
            changed2 = true;
            save("third.txt");
        }
        if ((changed || initial) && now > lastEvent + observe) throw TestOver();
        if (runs.size() > 8 || steady_clock::now() > t0Real + seconds(60)) throw TestOver();
    };
    auto reportError = [&](const std::wstring&)
    {
        log("error reported");
        std::this_thread::sleep_for(milliseconds(500)); //RealTimeSync: 15 seconds
        if (name == "change-during-error" && errors.empty()) save("second.txt");
        std::this_thread::sleep_for(milliseconds(500));
        lastEvent = test_clock::now();
        errors.push_back(lastEvent);
        if (runs.size() > 8) throw TestOver();
        const bool pressRetry = name == "cancelled-retry-button" || (name == "retry-button" && errors.size() == 2);
        log(pressRetry ? "user presses \"Retry\"" : "error report returns \"to retry\"");
        return pressRetry;
    };

    try { rts::monitorDirectories({Zstring(dir.c_str())}, seconds(1), command, uiUpdate, reportError, milliseconds(20)); }
    catch (const TestOver&) {}

    if ((!changed && !initial) || runs.size() < (initial ? 1 : 2)) { std::cout << "test setup failed: " << runs.size() << " runs\n"; return 3; }

    //time from the end of error report n until the next command
    auto pauseAfter = [&](size_t n)
    {
        for (const Run& r : runs)
            if (n < errors.size() && r.time >= errors[n]) return duration_cast<milliseconds>(r.time - errors[n]).count();
        return milliseconds::rep(-1);
    };
    auto between = [](auto ms, int lo, int hi) { return lo <= ms && ms <= hi; };

    const size_t afterChange = runs.size() - 1;
    bool ok = false;
    if      (name == "retry-after-failure" || name == "change-during-error" || name == "change-during-command") ok = afterChange == 2;
    else if (name == "retry-keeps-change")        ok = afterChange == 2 && runs[2].path.ends_with("/first.txt");
    else if (name == "no-stale-change")           ok = afterChange == 3 && runs[2].path.ends_with("/first.txt") && runs[3].path.ends_with("/third.txt");
    else if (name == "initial-run-fails")         ok = runs.size() == 2 && between(pauseAfter(0), 900, 2000);
    else if (name == "permanent-failure")         ok = afterChange == 3 && between(pauseAfter(0), 900, 2000) && between(pauseAfter(1), 14000, 17000);
    else if (name == "new-change-after-failures") ok = changed2 && runs.size() >= 4 && runs[3].path.ends_with("/second.txt") && between(pauseAfter(1), 1900, 4000) && between(pauseAfter(2), 900, 2000);
    else if (name == "retry-button")              ok = between(pauseAfter(1), 0, 500);
    else if (name == "cancelled")
    {
        ok = afterChange == 6 && runs[2].path.ends_with("/first.txt");
        for (const auto& [n, pause] : {std::pair(0, 600), {1, 1200}, {2, 2400}, {3, 3600}, {4, 3600}})
            ok = ok && between(pauseAfter(n), pause * 1000, (pause + 30) * 1000);
    }
    else if (name == "cancelled-new-change")      ok = changed2 && runs.size() == 5 && between(pauseAfter(0), 600000, 630000) &&
                                                       runs[3].path.ends_with("/second.txt") && between(pauseAfter(1), 1900, 4000) && between(pauseAfter(2), 600000, 630000);
    else if (name == "cancelled-retry-button")    ok = afterChange == 2 && between(pauseAfter(0), 0, 500) && runs[2].path.ends_with("/first.txt");
    else if (name == "no-self-trigger")           ok = afterChange == 1;
    else { std::cout << "unknown test\n"; return 3; }
    std::cout << (ok ? "ok    " : "FAIL  ") << name << ": " << afterChange << " command run(s) after the initial one" << std::endl;
    return ok ? 0 : 1;
}
}


int main(int argc, char* argv[])
{
    if (argc != 3) { std::cerr << "usage: monitor_test <folder> <test name>|all\n"; return 3; }
    const std::string dir = argv[1], name = argv[2];
    if (name != "all") return runTest(dir, name);

    int rv = 0;
    for (const char* n : {"retry-after-failure", "retry-keeps-change", "no-stale-change", "initial-run-fails", "permanent-failure", "new-change-after-failures",
                          "retry-button", "cancelled", "cancelled-retry-button", "cancelled-new-change", "no-self-trigger", "change-during-error"})
    {
        fs::create_directory(dir + "/" + n); //must not exist yet
        rv = std::max(rv, runTest(dir + "/" + n, n));
    }
    return rv;
}
