/*  Headless driver for the FreeFileSync engine: compare() + synchronize() on local folders, no GUI.
    Mirrors Application::runBatchMode() (dir locks held over compare + sync, same call order and parameters).

    ffs_headless left=<dir> right=<dir> [more pairs: left2= right2= ...] [key=value ...]
      variant=twoway|mirror|update|custom:<6 letters>  (custom, by changes: L create/update/delete, R create/update/delete; each l, r or -)
      cmp=time|content|size        symlinks=exclude|link|follow     tolerance=<sec>   timeshift=<min>[,<min>]
      delete=recycler|permanent|versioning  versdir=<dir>  versstyle=replace|folder|file  maxage= countmin= countmax=
      include=<phrase> exclude=<phrase> (newline or | separated)    sizemin=<bytes> sizemax=<bytes>
      verify=0|1 failsafe=0|1 perms=0|1 locks=0|1  parallel=<n>
      warn=continue|cancel         onerror=ignore|cancel|retry:<n>  (retry n times, then ignore)
      plan=1                       compare only, print the plan
      hook=<regex>::<shell command>   run once, when a status or log line first matches (repeatable)
      cancel=<regex>               user-cancel when a status or log line first matches
      time=<epoch sec>             sync start time (used by versioning time stamps)
      act=<action>                 what a user does in the GUI between compare and sync (repeatable, in order):
          refilter:<exclude phrase>              change the filter without comparing again (applyFiltering)
          exclude:<phrase>                       context menu "exclude via filter" (addHardFiltering)
          delete:<L|R>:<rel path>[,<rel path>]   delete selected rows (deleteFiles; uses delete=recycler|permanent)
          rename:<L|R>:<rel path>:<new name>     rename a row (renameItems)
          copyto:<L|R>:<rel path>:<overwrite 0|1>:<target dir>   "Copy to..." with relative paths
          dir:<l|r|->:<rel path>                 set the sync direction by hand
    Exit code: 0 ok, 1 finished with errors/warnings, 2 cancelled, 3 fatal                                                       */
#include <iostream>
#include <regex>
#include <map>
#include <cstdlib>
#include <zen/globals.h>
#include <zen/thread.h>
#include <FreeFileSync/Source/base/comparison.h>
#include <FreeFileSync/Source/base/synchronization.h>
#include <FreeFileSync/Source/base/algorithm.h>
#include <FreeFileSync/Source/afs/concrete.h>

using namespace zen;
using namespace fff;

namespace
{
struct Cancelled {};

std::string u8(const std::wstring& s) { std::string t = utfTo<std::string>(s); for (char& c : t) if (c == '\n') c = ' '; return t; }

struct Hook { std::regex re; std::string cmd; bool done = false; };

struct Callback : public ProcessCallback
{
    std::vector<Hook> hooks;
    std::optional<std::regex> cancelRe;
    int retries = 0; bool cancelOnError = false, cancelOnWarning = false, verbose = false;
    int errors = 0, warnings = 0;
    int itemsDone = 0, itemsTotal = 0; int64_t bytesDone = 0, bytesTotal = 0;
    ProcessPhase phase = ProcessPhase::none;

    void observe(const std::string& line)
    {
        for (Hook& h : hooks)
            if (!h.done && std::regex_search(line, h.re))
            {
                h.done = true;
                std::cout << "HOOK    " << h.cmd << " -> " << std::flush;
                std::cout << std::system(h.cmd.c_str()) << std::endl;
            }
        if (cancelRe && std::regex_search(line, *cancelRe)) { std::cout << "CANCEL  on: " << line << std::endl; throw Cancelled(); }
    }
    void updateDataProcessed(int i, int64_t b) override { itemsDone += i; bytesDone += b; }
    void updateDataTotal    (int i, int64_t b) override { itemsTotal += i; bytesTotal += b; }
    void requestUiUpdate(bool) override {}
    void updateStatus(std::wstring&& msg) override { const std::string s = u8(msg); if (verbose) std::cout << "STATUS  " << s << std::endl; observe("STATUS " + s); }
    void logMessage(const std::wstring& msg, MsgType t) override
    {
        const std::string s = u8(msg);
        if (t == MsgType::error) ++errors; else if (t == MsgType::warning) ++warnings;
        std::cout << (t == MsgType::error ? "LOG-ERR " : t == MsgType::warning ? "LOG-WRN " : "LOG     ") << s << std::endl;
        observe("LOG " + s);
    }
    void reportWarning(const std::wstring& msg, bool& active) override
    {
        if (!active) return;
        ++warnings; std::cout << "WARNING " << u8(msg) << std::endl; observe("WARNING " + u8(msg));
        if (cancelOnWarning) throw Cancelled();
    }
    Response reportError(const ErrorInfo& e) override
    {
        std::cout << "ERROR   (try " << e.retryNumber << ") " << u8(e.msg) << std::endl; observe("ERROR " + u8(e.msg));
        if (static_cast<int>(e.retryNumber) < retries) return retry;
        ++errors;
        if (cancelOnError) throw Cancelled();
        return ignore;
    }
    void reportFatalError(const std::wstring& msg) override { ++errors; std::cout << "FATAL   " << u8(msg) << std::endl; }
    void initNewPhase(int items, int64_t bytes, ProcessPhase p) override
    {
        itemsDone = 0; bytesDone = 0; itemsTotal = items; bytesTotal = bytes; phase = p;
        std::cout << "PHASE   " << (p == ProcessPhase::scan ? "scan" : p == ProcessPhase::binaryCompare ? "content" : p == ProcessPhase::sync ? "sync" : "none")
                  << " items=" << items << " bytes=" << bytes << std::endl;
        observe("PHASE " + std::to_string(static_cast<int>(p)));
    }
};

const char* opName(SyncOperation op)
{
    switch (op)
    {
        case SO_CREATE_LEFT: return "create-left";         case SO_CREATE_RIGHT: return "create-right";
        case SO_DELETE_LEFT: return "delete-left";         case SO_DELETE_RIGHT: return "delete-right";
        case SO_OVERWRITE_LEFT: return "overwrite-left";   case SO_OVERWRITE_RIGHT: return "overwrite-right";
        case SO_MOVE_LEFT_FROM: return "move-left-from";   case SO_MOVE_LEFT_TO: return "move-left-to";
        case SO_MOVE_RIGHT_FROM: return "move-right-from"; case SO_MOVE_RIGHT_TO: return "move-right-to";
        case SO_RENAME_LEFT: return "rename-left";         case SO_RENAME_RIGHT: return "rename-right";
        case SO_DO_NOTHING: return "nothing";              case SO_EQUAL: return "equal";
        case SO_UNRESOLVED_CONFLICT: return "conflict";
    }
    return "?";
}

void printPlan(const ContainerObject& con)
{
    auto line = [](const FileSystemObject& o, const char* kind)
    {
        std::cout << "PLAN    " << opName(o.getSyncOperation()) << " " << kind << (o.isActive() ? "" : " [excluded]") << " "
                  << (o.isEmpty<SelectSide::left >() ? std::string("-") : utfTo<std::string>(o.getRelativePath<SelectSide::left >())) << " | "
                  << (o.isEmpty<SelectSide::right>() ? std::string("-") : utfTo<std::string>(o.getRelativePath<SelectSide::right>()));
        if (o.getCategory() == FILE_CONFLICT || o.getCategory() == FILE_TIME_INVALID) std::cout << " {" << u8(getCategoryDescription(o)) << "}";
        std::cout << std::endl;
    };
    for (const FilePair& f    : con.files     ()) line(f, "file");
    for (const SymlinkPair& s : con.symlinks  ()) line(s, "link");
    for (const FolderPair& d  : con.subfolders()) { line(d, "dir"); printPlan(d); }
}

FileSystemObject* findItem(ContainerObject& con, const std::string& relPath)
{
    FileSystemObject* found = nullptr;
    auto test = [&](FileSystemObject& o)
    {
        if ((!o.isEmpty<SelectSide::left >() && utfTo<std::string>(o.getRelativePath<SelectSide::left >()) == relPath) ||
            (!o.isEmpty<SelectSide::right>() && utfTo<std::string>(o.getRelativePath<SelectSide::right>()) == relPath)) found = &o;
    };
    for (FilePair& f    : con.files     ()) test(f);
    for (SymlinkPair& l : con.symlinks  ()) test(l);
    for (FolderPair& d  : con.subfolders()) { test(d); if (!found) found = findItem(d, relPath); }
    return found;
}

SyncDirection dirOf(char c) { return c == 'l' ? SyncDirection::left : c == 'r' ? SyncDirection::right : SyncDirection::none; }
}

int main(int argc, char* argv[])
{
    std::map<std::string, std::string> a; Callback cb; std::vector<std::string> actions;
    for (int i = 1; i < argc; ++i)
    {
        const std::string s = argv[i]; const size_t p = s.find('=');
        if (p == std::string::npos) { std::cerr << "bad argument: " << s << "\n"; return 3; }
        const std::string k = s.substr(0, p), v = s.substr(p + 1);
        if (k == "hook") { const size_t q = v.find("::"); cb.hooks.push_back({std::regex(v.substr(0, q)), v.substr(q + 2)}); }
        else if (k == "act") actions.push_back(v);
        else a[k] = v;
    }
    auto get = [&](const std::string& k, const std::string& def) { const auto it = a.find(k); return it == a.end() ? def : it->second; };
    auto filterText = [](std::string s) { for (char& c : s) if (c == '|') c = '\n'; return utfTo<Zstring>(s); };

    cb.verbose = get("verbose", "0") == "1";
    if (a.contains("cancel")) cb.cancelRe = std::regex(a["cancel"]);
    cb.cancelOnWarning = get("warn", "continue") == "cancel";
    if (const std::string e = get("onerror", "ignore"); e == "cancel") cb.cancelOnError = true;
    else if (e.starts_with("retry:")) cb.retries = std::stoi(e.substr(6));

    MainConfiguration cfg;
    const std::string cmp = get("cmp", "time"), var = get("variant", "twoway"), sl = get("symlinks", "exclude"), del = get("delete", "recycler"), vs = get("versstyle", "replace");
    cfg.cmpCfg.compareVar = cmp == "content" ? CompareVariant::content : cmp == "size" ? CompareVariant::size : CompareVariant::timeSize;
    cfg.cmpCfg.handleSymlinks = sl == "link" ? SymLinkHandling::asLink : sl == "follow" ? SymLinkHandling::follow : SymLinkHandling::exclude;
    if (a.contains("timeshift")) { std::string s = a["timeshift"]; for (size_t p = 0; p < s.size();) { size_t q = s.find(',', p); if (q == std::string::npos) q = s.size(); cfg.cmpCfg.ignoreTimeShiftMinutes.push_back(std::stoi(s.substr(p, q - p))); p = q + 1; } }
    if (var.starts_with("custom:")) { const std::string c = var.substr(7); DirectionByChange d; d.left = {dirOf(c[0]), dirOf(c[1]), dirOf(c[2])}; d.right = {dirOf(c[3]), dirOf(c[4]), dirOf(c[5])}; cfg.syncCfg.directionCfg.dirs = d; }
    else cfg.syncCfg.directionCfg = getDefaultSyncCfg(var == "mirror" ? SyncVariant::mirror : var == "update" ? SyncVariant::update : SyncVariant::twoWay);
    cfg.syncCfg.deletionVariant = del == "permanent" ? DeletionVariant::permanent : del == "versioning" ? DeletionVariant::versioning : DeletionVariant::recycler;
    cfg.syncCfg.versioningFolderPhrase = utfTo<Zstring>(get("versdir", ""));
    cfg.syncCfg.versioningStyle = vs == "folder" ? VersioningStyle::timestampFolder : vs == "file" ? VersioningStyle::timestampFile : VersioningStyle::replace;
    cfg.syncCfg.versionMaxAgeDays = std::stoi(get("maxage", "0")); cfg.syncCfg.versionCountMin = std::stoi(get("countmin", "0")); cfg.syncCfg.versionCountMax = std::stoi(get("countmax", "0"));
    if (a.contains("include")) cfg.globalFilter.includeFilter = filterText(a["include"]);
    if (a.contains("exclude")) cfg.globalFilter.excludeFilter = filterText(a["exclude"]);
    if (a.contains("sizemin")) { cfg.globalFilter.sizeMin = std::stoull(a["sizemin"]); cfg.globalFilter.unitSizeMin = UnitSize::byte; }
    if (a.contains("sizemax")) { cfg.globalFilter.sizeMax = std::stoull(a["sizemax"]); cfg.globalFilter.unitSizeMax = UnitSize::byte; }
    cfg.firstPair.folderPathPhraseLeft = utfTo<Zstring>(get("left", "")); cfg.firstPair.folderPathPhraseRight = utfTo<Zstring>(get("right", ""));
    for (int n = 2; a.contains("left" + std::to_string(n)); ++n)
    {
        LocalPairConfig lp; lp.folderPathPhraseLeft = utfTo<Zstring>(a["left" + std::to_string(n)]); lp.folderPathPhraseRight = utfTo<Zstring>(a["right" + std::to_string(n)]);
        cfg.additionalPairs.push_back(lp);
    }
    if (const size_t par = std::stoul(get("parallel", "1")); par > 1)
        for (const LocalPairConfig* lp : [&] { std::vector<const LocalPairConfig*> v{&cfg.firstPair}; for (auto& x : cfg.additionalPairs) v.push_back(&x); return v; }())
        { setDeviceParallelOps(cfg.deviceParallelOps, lp->folderPathPhraseLeft, par); setDeviceParallelOps(cfg.deviceParallelOps, lp->folderPathPhraseRight, par); }

    int rc = 0;
    initAfs({});
    ZEN_ON_SCOPE_EXIT(teardownAfs());
    try
    {
        const auto startTime = a.contains("time") ? std::chrono::system_clock::from_time_t(std::stoll(a["time"])) : std::chrono::system_clock::now();
        WarningDialogs warnings; std::unique_ptr<LockHolder> locks;
        FolderComparison folderCmp = compare(warnings, std::stoi(get("tolerance", "2")), nullptr, false, get("locks", "1") == "1", locks, extractCompareCfg(cfg), cb);
        for (auto& base : asRange(folderCmp)) printPlan(base);
        for (const std::string& act : actions)
        {
            std::cout << "ACTION  " << act << std::endl;
            const size_t p1 = act.find(':'); const std::string kind = act.substr(0, p1), rest = act.substr(p1 + 1);
            auto part = [&](int n) { size_t b = 0; for (int i = 0; i < n; ++i) b = rest.find(':', b) + 1; return rest.substr(b, rest.find(':', b) - b); };
            auto item = [&](const std::string& rel)
            {
                for (auto& base : asRange(folderCmp)) if (FileSystemObject* o = findItem(base, rel)) return o;
                throw std::runtime_error("act: no such row: " + rel);
            };
            std::vector<FileSystemObject*> selL, selR; bool dummy = true;
            if (kind == "refilter") { cfg.globalFilter.excludeFilter = filterText(rest); applyFiltering(folderCmp, cfg); }
            else if (kind == "exclude") for (auto& base : asRange(folderCmp)) addHardFiltering(base, filterText(rest));
            else if (kind == "dir") setSyncDirectionRec(dirOf(part(0)[0]), *item(part(1)));
            else if (kind == "delete")
            {
                const std::string list = part(1);
                for (size_t b = 0; b < list.size();) { size_t e = list.find(',', b); if (e == std::string::npos) e = list.size(); (part(0) == "L" ? selL : selR).push_back(item(list.substr(b, e - b))); b = e + 1; }
                deleteFiles(selL, selR, extractDirectionCfg(folderCmp, cfg), del == "recycler", dummy, cb);
            }
            else if (kind == "rename")
            {
                (part(0) == "L" ? selL : selR).push_back(item(part(1)));
                const std::vector<Zstring> names{utfTo<Zstring>(part(2))}, none;
                renameItems(selL, selL.empty() ? none : names, selR, selR.empty() ? none : names, extractDirectionCfg(folderCmp, cfg), cb);
            }
            else if (kind == "copyto")
            {
                const std::vector<const FileSystemObject*> one{item(part(1))}, none;
                copyToAlternateFolder(part(0) == "L" ? one : none, part(0) == "L" ? none : one, utfTo<Zstring>(part(3)), true /*keepRelPaths*/, part(2) == "1", warnings, cb);
            }
            else throw std::runtime_error("unknown action: " + act);
            for (auto& base : asRange(folderCmp)) printPlan(base);
        }
        if (get("plan", "0") != "1" && !folderCmp.empty())
            synchronize(startTime, get("verify", "0") == "1", false, get("perms", "0") == "1", get("failsafe", "1") == "1", false, extractSyncCfg(cfg), folderCmp, warnings, cb);
        std::cout << "STATS   items=" << cb.itemsDone << "/" << cb.itemsTotal << " bytes=" << cb.bytesDone << "/" << cb.bytesTotal << std::endl;
        if (get("after", "0") == "1") for (auto& base : asRange(folderCmp)) printPlan(base);
        rc = cb.errors || cb.warnings ? 1 : 0;
    }
    catch (const Cancelled&) { rc = 2; }
    catch (const std::exception& e) { std::cout << "EXCEPTION " << e.what() << std::endl; rc = 3; }
    std::cout << "RESULT  rc=" << rc << " errors=" << cb.errors << " warnings=" << cb.warnings << std::endl;
    return rc;
}
