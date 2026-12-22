/*  Tests for afs/gdrive.cpp without Google: the real Google Drive code + the real compare/sync engine run against a fake Drive inside this process.
    The fake replaces zen::HttpSession (libcurl), so there is no network access and no account.
        gdrive_test <test name>      run one test (see TESTS at the end); exit code 0 = correct behavior or known issue, 1 = bug or unexpected pass, 3 = test is broken
        gdrive_test --list
    Every test states the CORRECT behavior, so it fails on an engine that has the bug. Folders are created below $FFS_TEST_BASE. Nothing is deleted.
    Build: build_gdrive_test.sh, run: run_gdrive_test.sh                                                                                              */

//--- Linux-only names used by zen/socket.h and the login code (never executed here) ---
#include <sys/socket.h>
#include <netdb.h>
#ifdef __APPLE__
    #define EAI_INPROGRESS  -100
    #define EAI_CANCELED    -101
    #define EAI_NOTCANCELED -102
    #define EAI_ALLDONE     -103
    #define EAI_INTR        -104
    #define EAI_IDN_ENCODE  -105
    #define SOCK_CLOEXEC  0
    #define SOCK_NONBLOCK 0
    static inline int accept4(int s, sockaddr* a, socklen_t* l, int) { return ::accept(s, a, l); }
#endif

#include <FreeFileSync/Source/afs/gdrive.cpp> //[!] the code under test, including its anonymous namespace

#include <iostream>
#include <fstream>
#include <sstream>
#include <filesystem>
#include <zlib.h>
#include <FreeFileSync/Source/afs/concrete.h>
#include <FreeFileSync/Source/afs/native.h>
#include <FreeFileSync/Source/base/comparison.h>
#include <FreeFileSync/Source/base/synchronization.h>
#include <FreeFileSync/Source/base/algorithm.h>

namespace stdfs = std::filesystem;

//======================================== fake Google Drive ========================================
namespace fake
{
struct Item
{
    std::string id, name, mime = "application/octet-stream", content, modifiedTime = "2024-01-01T00:00:00.000Z", parent, targetId, driveId /*empty: My Drive*/;
    bool starred = false, trashed = false /*explicitly*/;
};

const char GOOGLE_DOC[] = "application/vnd.google-apps.document";

std::recursive_mutex mtx;
std::vector<Item> items; //in "order returned by Google"
std::vector<std::pair<std::string /*id*/, std::string /*name*/>> sharedDrives;
std::map<std::string /*driveId; empty: user change log*/, std::vector<std::string /*itemId*/>> changeLog;
bool notifyChildrenOfTrashedFolder = true; //undocumented by Google => tests cover both
std::map<std::string, std::pair<std::string /*name*/, std::string /*JSON*/>> uploadSessions;
int nextId = 1;
std::vector<std::string> requestLog;

//called without lock; may change the fake drive ("another device"), sleep, or throw SysError ("network drop")
std::function<void(const std::string& request)>                    onRequest;       //before processing
std::function<void(const std::string& request)>                    onAfterListing;  //response of files.list is ready, but not yet received by FreeFileSync
std::function<void(const std::string& fileName, uint64_t bytesIn)> onUploadProgress;
std::function<std::string /*error JSON*/(const std::string& fileName)> onUploadCommit; //all bytes received; non-empty: refuse

Item* find(const std::string& id) { for (Item& i : items) if (i.id == id) return &i; return nullptr; }

bool isTrashed(const Item& i)
{
    if (i.trashed) return true;
    const Item* p = find(i.parent);
    return p && isTrashed(*p);
}
void log(const Item& i) { changeLog[i.driveId].push_back(i.id); } //direct changes to items in a shared drive are in the shared drive's log only

std::string add(Item i)
{
    std::lock_guard dummy(mtx);
    if (i.id.empty()) i.id = "id-" + std::to_string(nextId++);
    if (const Item* p = find(i.parent)) i.driveId = p->driveId;
    for (const auto& [driveId, name] : sharedDrives) if (i.parent == driveId) i.driveId = driveId;
    items.push_back(i); log(i);
    return i.id;
}
std::string addFile  (const std::string& parent, const std::string& name, const std::string& content, const std::string& modTime = "2024-01-01T00:00:00.000Z") { return add({.name = name, .content = content, .modifiedTime = modTime, .parent = parent}); }
std::string addFolder(const std::string& parent, const std::string& name, bool starred = false) { return add({.name = name, .mime = gdriveFolderMimeType, .parent = parent, .starred = starred}); }

void removeForever(const std::string& id)
{
    std::lock_guard dummy(mtx);
    for (const std::string& drive : {find(id)->driveId}) changeLog[drive].push_back(id);
    std::vector<std::string> children;
    for (const Item& i : items) if (i.parent == id) children.push_back(i.id);
    std::erase_if(items, [&](const Item& i) { return i.id == id; });
    for (const std::string& c : children) removeForever(c);
}
void logChildren(const std::string& id) { for (const Item& i : items) if (i.parent == id) { log(i); logChildren(i.id); } }
void trash(const std::string& id)
{
    std::lock_guard dummy(mtx);
    find(id)->trashed = true; log(*find(id));
    if (notifyChildrenOfTrashedFolder) logChildren(id);
}

JsonValue toJson(const Item& i)
{
    JsonValue v(JsonValue::Type::object);
    v.objectVal.set("id", i.id); v.objectVal.set("name", i.name); v.objectVal.set("mimeType", i.mime); v.objectVal.set("modifiedTime", i.modifiedTime);
    v.objectVal.set("trashed", isTrashed(i));
    if (i.driveId.empty()) v.objectVal.set("ownedByMe", true); else v.objectVal.set("driveId", i.driveId);
    if (i.mime != gdriveFolderMimeType && i.mime != gdriveShortcutMimeType) v.objectVal.set("size", std::to_string(i.content.size()));
    v.objectVal.set("parents", std::vector<JsonValue> {JsonValue(i.parent)});
    if (!i.targetId.empty()) { JsonValue s(JsonValue::Type::object); s.objectVal.set("targetId", i.targetId); v.objectVal.set("shortcutDetails", std::move(s)); }
    return v;
}
std::string errorJson(int code, const std::string& msg) { return "{\"error\":{\"errors\":[{\"message\":\"" + msg + "\"}],\"code\":" + std::to_string(code) + ",\"message\":\"" + msg + "\"}}"; }

std::string gunzip(const std::string& in)
{
    z_stream z{}; ::inflateInit2(&z, 16 + MAX_WBITS);
    std::string out; std::vector<char> buf(1 << 16);
    z.next_in = reinterpret_cast<Bytef*>(const_cast<char*>(in.data())); z.avail_in = static_cast<uInt>(in.size());
    int rc = Z_OK;
    while (rc == Z_OK) { z.next_out = reinterpret_cast<Bytef*>(buf.data()); z.avail_out = static_cast<uInt>(buf.size()); rc = ::inflate(&z, Z_NO_FLUSH); out.append(buf.data(), buf.size() - z.avail_out); }
    ::inflateEnd(&z);
    if (rc != Z_STREAM_END) throw SysError(L"fake drive: incomplete upload");
    return out;
}

int process(const std::string& relPath, const std::vector<CurlOption>& options, std::string& response,
            const std::function<size_t(std::span<char> buf)>& readRequest, const std::function<void(const std::string_view header)>& receiveHeader)
{
    std::string method = readRequest ? "PUT" : "GET", body;
    for (const CurlOption& o : options)
        if      (o.option == CURLOPT_POSTFIELDS   ) { body = reinterpret_cast<const char*>(o.value); if (method == "GET") method = "POST"; }
        else if (o.option == CURLOPT_CUSTOMREQUEST) method = reinterpret_cast<const char*>(o.value);

    const size_t q = relPath.find('?');
    const std::string path = relPath.substr(0, q);
    std::map<std::string, std::string> par;
    if (q != std::string::npos) for (const auto& [n, v] : xWwwFormUrlDecode(relPath.substr(q + 1))) par[n] = v;
    const std::string request = method + ' ' + path + (par.contains("q") ? ' ' + par["q"] : "");
    { std::lock_guard dummy(mtx); requestLog.push_back(request); }
    if (onRequest) onRequest(request); //throw SysError

    const std::string filesPrefix = "/drive/v3/files/";

    //--- upload, step 2 ---
    if (path.starts_with("/upload/session/"))
    {
        std::pair<std::string, std::string> session;
        { std::lock_guard dummy(mtx); session = uploadSessions.at(path); }
        std::string raw; std::vector<char> buf(64 * 1024);
        for (;;)
        {
            const size_t n = readRequest({buf.data(), buf.size()}); //throw X => like libcurl: request is aborted, Google does not create the file
            if (n == 0) break;
            raw.append(buf.data(), n);
            if (onUploadProgress) onUploadProgress(session.first, raw.size());
        }
        if (onUploadCommit)
            if (const std::string err = onUploadCommit(session.first); !err.empty()) { response = err; return 403; }
        std::lock_guard dummy(mtx);
        const JsonValue meta = parseJson(session.second);
        Item i{.name = *getPrimitiveFromJsonObject(meta, "name"), .content = gunzip(raw), .parent = getChildFromJsonObject(meta, "parents")->arrayVal.at(0).primVal};
        if (const auto mt = getPrimitiveFromJsonObject(meta, "modifiedTime")) i.modifiedTime = *mt; else i.modifiedTime = "2025-05-05T00:00:00.000Z";
        response = "{\"id\":\"" + add(i) + "\"}";
        return 200;
    }

    bool afterListing = false;
    const int rc = [&]
    {
        std::lock_guard dummy(mtx);
        JsonValue out(JsonValue::Type::object);
        auto reply = [&] { response = serializeJson(out, "", ""); return 200; };
        auto fail  = [&](int code, const char* msg) { response = errorJson(code, msg); return code; };

        if (path == "/upload/drive/v3/files")
        {
            const std::string url = "/upload/session/" + std::to_string(nextId++);
            uploadSessions[url] = {*getPrimitiveFromJsonObject(parseJson(body), "name"), body};
            if (receiveHeader) receiveHeader("Location: https://www.googleapis.com" + url + "\r\n");
            return 200;
        }
        if (path == "/drive/v3/files/root") { out.objectVal.set("id", "ROOT"); return reply(); }
        if (path == "/drive/v3/about") { response = R"({"storageQuota":{"usage":"0","limit":"1000000000000"}})"; return 200; }
        if (path == "/drive/v3/changes/startPageToken") { out.objectVal.set("startPageToken", std::to_string(changeLog[par["driveId"]].size())); return reply(); }
        if (path == "/drive/v3/changes")
        {
            const auto& cl = changeLog[par["driveId"]];
            std::vector<std::string> ids; //"changes: only most recent state of an item"
            for (size_t n = std::stoul(par["pageToken"]); n < cl.size(); ++n) { std::erase(ids, cl[n]); ids.push_back(cl[n]); }
            std::vector<JsonValue> changes;
            for (const std::string& id : ids)
            {
                JsonValue c(JsonValue::Type::object);
                c.objectVal.set("kind", "drive#change"); c.objectVal.set("changeType", "file"); c.objectVal.set("fileId", id);
                const Item* i = find(id);
                c.objectVal.set("removed", !i);
                if (i) c.objectVal.set("file", toJson(*i));
                changes.push_back(std::move(c));
            }
            out.objectVal.set("kind", "drive#changeList"); out.objectVal.set("newStartPageToken", std::to_string(cl.size())); out.objectVal.set("changes", std::move(changes));
            return reply();
        }
        if (path == "/drive/v3/drives")
        {
            std::vector<JsonValue> drives;
            for (const auto& [id, name] : sharedDrives) { JsonValue d(JsonValue::Type::object); d.objectVal.set("id", id); d.objectVal.set("name", name); drives.push_back(std::move(d)); }
            out.objectVal.set("drives", std::move(drives));
            return reply();
        }
        if (path == "/drive/v3/files" && method == "GET")
        {
            const std::string query = par["q"];
            std::vector<JsonValue> files;
            for (const Item& i : items)
                if (!isTrashed(i))
                    if (query.starts_with("starred") ? (i.starred && i.mime == gdriveFolderMimeType) : query.starts_with("'" + i.parent + "' in parents"))
                        files.push_back(toJson(i));
            out.objectVal.set("incompleteSearch", false); out.objectVal.set("files", std::move(files));
            afterListing = !query.starts_with("starred");
            return reply();
        }
        if (path == "/drive/v3/files" && method == "POST")
        {
            const JsonValue meta = parseJson(body);
            out.objectVal.set("id", add({.name = *getPrimitiveFromJsonObject(meta, "name"), .mime = *getPrimitiveFromJsonObject(meta, "mimeType"), .parent = getChildFromJsonObject(meta, "parents")->arrayVal.at(0).primVal}));
            return reply();
        }
        if (path.starts_with(filesPrefix) && path.ends_with("/copy"))
        {
            const Item* source = find(beforeLast(path.substr(filesPrefix.size()), '/', IfNotFoundReturn::none));
            if (!source) return fail(404, "File not found.");
            const JsonValue meta = parseJson(body);
            Item i{.name = *getPrimitiveFromJsonObject(meta, "name"), .mime = source->mime, .content = source->content, .modifiedTime = *getPrimitiveFromJsonObject(meta, "modifiedTime"),
                   .parent = getChildFromJsonObject(meta, "parents")->arrayVal.at(0).primVal};
            out.objectVal.set("id", add(i));
            return reply();
        }
        if (path.starts_with(filesPrefix))
        {
            const std::string id = path.substr(filesPrefix.size());
            Item* i = find(id);
            if (!i) return fail(404, "File not found.");
            if (method == "DELETE") { removeForever(id); return 204; }
            if (method == "PATCH")
            {
                const JsonValue meta = parseJson(body);
                if (getPrimitiveFromJsonObject(meta, "trashed")) { trash(id); return out.objectVal.set("trashed", true), reply(); }
                if (const auto n  = getPrimitiveFromJsonObject(meta, "name"        )) i->name = *n;
                if (const auto mt = getPrimitiveFromJsonObject(meta, "modifiedTime")) i->modifiedTime = *mt;
                if (par.contains("addParents")) i->parent = par["addParents"];
                log(*i); out = toJson(*i); return reply();
            }
            if (par["alt"] == "media")
            {
                if (i->mime == GOOGLE_DOC) return fail(403, "Only files with binary content can be downloaded. Use Export with Docs Editors files.");
                response = i->content; return 200;
            }
            out = toJson(*i); return reply();
        }
        std::cerr << "fake drive: unknown request " << method << ' ' << relPath << std::endl; ::_exit(3);
    }();
    if (afterListing && onAfterListing) onAfterListing(request);
    return rc;
}

std::string dump(const std::string& parent, const std::string& indent = "    ")
{
    std::string s;
    for (const Item& i : items)
        if (i.parent == parent)
        {
            s += indent + i.name + "  [" + i.id + (i.trashed ? ", TRASHED" : "") + "] " + i.modifiedTime + " size=" + std::to_string(i.content.size()) + '\n';
            s += dump(i.id, indent + "    ");
        }
    return s;
}
}

//--- libcurl/curl_wrap.cpp + afs/init_curl_libssh2.cpp + afs/concrete.cpp ---
void zen::libcurlInit() {}
void zen::libcurlTearDown() {}
std::wstring zen::formatCurlStatusCode(CURLcode sc) { return L"curl " + numberTo<std::wstring>(static_cast<int>(sc)); }
HttpSession::HttpSession(const Zstring& server, bool, const Zstring&) : serverPrefix_(server.c_str()) {}
HttpSession::~HttpSession() {}
HttpSession::Result HttpSession::perform(const std::string& serverRelPath, const std::vector<std::string>&, const std::vector<CurlOption>& extraOptions,
                                         const std::function<void  (std::span<const char> buf)>& writeResponse, const std::function<size_t(std::span<char> buf)>& readRequest,
                                         const std::function<void  (const std::string_view header)>& receiveHeader, int)
{
    std::string response;
    const int status = fake::process(serverRelPath, extraOptions, response, readRequest, receiveHeader);
    if (writeResponse && !response.empty()) writeResponse(response);
    lastSuccessfulUseTime_ = std::chrono::steady_clock::now();
    return {status};
}
class UniSessionCounter::Impl {};
UniSessionCounter::UniSessionCounter() {}
UniSessionCounter::~UniSessionCounter() {}
std::unique_ptr<UniSessionCounter> zen::createUniSessionCounter() { return std::make_unique<UniSessionCounter>(); }
class zen::UniCounterCookie {};
std::shared_ptr<UniCounterCookie> zen::getLibsshCurlUnifiedInitCookie(Global<UniSessionCounter>&) { return std::make_shared<UniCounterCookie>(); }
UniInitializer::UniInitializer(UniSessionCounter& sessionCount) : sessionCount_(sessionCount) {}
UniInitializer::~UniInitializer() {}

void fff::initAfs(const AfsConfig&) {}
void fff::teardownAfs() {}
AbstractPath fff::getNullPath() { return createItemPathNativeNoFormatting(Zstring()); }
AbstractPath fff::createAbstractPath(const Zstring& phrase) { return acceptsItemPathPhraseGdrive(phrase) ? createItemPathGdrive(phrase) : createItemPathNative(phrase); }

//======================================== test helpers ========================================
namespace
{
const char EMAIL[] = "tester@example.com";
const Zstring DRIVE = Zstr("gdrive:/tester@example.com");
stdfs::path root; //test folder of this run

struct TestFailed { std::string msg; };
void expect(bool cond, const std::string& msg) { if (!cond) throw TestFailed{msg}; }

std::string u8(const std::wstring& s) { std::string t = utfTo<std::string>(s); for (char& c : t) if (c == '\n') c = ' '; return t; }

void writeLocal(const stdfs::path& p, const std::string& content, time_t modTime)
{
    stdfs::create_directories(p.parent_path());
    std::ofstream(p, std::ios::binary) << content;
    const timespec t[2] = {{modTime, 0}, {modTime, 0}};
    ::utimensat(AT_FDCWD, p.c_str(), t, 0);
}
std::string readLocal(const stdfs::path& p) { std::ifstream f(p, std::ios::binary); std::stringstream s; s << f.rdbuf(); return f ? s.str() : "<missing>"; }

const time_t T2024 = 1704067200; //2024-01-01T00:00:00Z

void startSession() //like starting FreeFileSync
{
    gdriveInit(Zstring((root / "GoogleDrive").c_str()), Zstring());
}
void createAccount() //write the account's buffer file like after a login
{
    stdfs::create_directories(root / "GoogleDrive");
    startSession();
    GdriveAccessInfo ai; ai.accessToken = {"token", std::time(nullptr) + 100000}; ai.refreshToken = "refresh"; ai.userInfo = {L"Tester", EMAIL};
    GdriveAccessBuffer accessBuf(ai);
    const auto timeout = std::make_shared<int>(10); accessBuf.setContextTimeout(timeout);
    GdriveDrivesBuffer drivesBuf(accessBuf);
    MemoryStreamOut body; accessBuf.serialize(body); drivesBuf.serialize(body);
    MemoryStreamOut out; writeArray(out, DB_FILE_DESCR, sizeof(DB_FILE_DESCR)); writeNumber<int32_t>(out, DB_FILE_VERSION); out.ref() += compress(body.ref(), 4);
    setFileContent(Zstring((root / "GoogleDrive" / (std::string(EMAIL) + ".db")).c_str()), out.ref(), nullptr);
}
void restartFreeFileSync() { gdriveTeardown(); startSession(); }
void waitSyncInterval() { std::this_thread::sleep_for(GDRIVE_SYNC_INTERVAL + std::chrono::milliseconds(200)); }

struct Cancelled {};
struct Callback : public ProcessCallback
{
    std::vector<std::string> errors, warnings;
    std::atomic<bool> cancel{false};
    void check() { if (cancel) throw Cancelled(); }
    void updateDataProcessed(int, int64_t) override {}
    void updateDataTotal    (int, int64_t) override {}
    void requestUiUpdate(bool) override { check(); }
    void updateStatus(std::wstring&&) override { check(); }
    void logMessage(const std::wstring& msg, MsgType t) override { std::cout << "LOG     " << u8(msg) << std::endl; if (t == MsgType::error) errors.push_back(u8(msg)); }
    void reportWarning(const std::wstring& msg, bool&) override { std::cout << "WARNING " << u8(msg) << std::endl; warnings.push_back(u8(msg)); }
    Response reportError(const ErrorInfo& e) override { std::cout << "ERROR   " << u8(e.msg) << std::endl; errors.push_back(u8(e.msg)); return ignore; }
    void reportFatalError(const std::wstring& msg) override { std::cout << "FATAL   " << u8(msg) << std::endl; errors.push_back(u8(msg)); }
    void initNewPhase(int items, int64_t bytes, ProcessPhase p) override { std::cout << "PHASE   " << static_cast<int>(p) << " items=" << items << " bytes=" << bytes << std::endl; }
};

struct Options
{
    SyncVariant variant = SyncVariant::mirror;
    DeletionVariant deletion = DeletionVariant::permanent;
    SymLinkHandling links = SymLinkHandling::exclude;
    bool sync = true;
    bool failSafe = true;
    std::function<void()> beforeSync;
};
struct Result { std::vector<std::string> plan, errors, warnings; bool cancelled = false; bool has(const std::string& s) const { return std::find(plan.begin(), plan.end(), s) != plan.end(); } };

void collect(const ContainerObject& con, std::vector<std::string>& plan)
{
    auto line = [&](const FileSystemObject& o)
    {
        const SyncOperation op = o.getSyncOperation();
        const std::string name = utfTo<std::string>(o.isEmpty<SelectSide::left>() ? o.getRelativePath<SelectSide::right>() : o.getRelativePath<SelectSide::left>());
        plan.push_back((op == SO_EQUAL ? "equal " : op == SO_DELETE_LEFT ? "delete-left " : op == SO_DELETE_RIGHT ? "delete-right " : op == SO_CREATE_LEFT ? "create-left " : op == SO_CREATE_RIGHT ? "create-right " :
                        op == SO_OVERWRITE_LEFT ? "overwrite-left " : op == SO_OVERWRITE_RIGHT ? "overwrite-right " : op == SO_DO_NOTHING ? "nothing " : op == SO_UNRESOLVED_CONFLICT ? "conflict " : "other ") + name);
        std::cout << "PLAN    " << plan.back() << std::endl;
    };
    for (const FilePair&    f : con.files     ()) line(f);
    for (const SymlinkPair& l : con.symlinks  ()) line(l);
    for (const FolderPair&  d : con.subfolders()) { line(d); collect(d, plan); }
}

Result run(const Zstring& left, const Zstring& right, const Options& o, Callback& cb)
{
    std::cout << "--- compare " << utfTo<std::string>(left) << " | " << utfTo<std::string>(right) << std::endl;
    MainConfiguration cfg;
    cfg.cmpCfg.handleSymlinks = o.links;
    cfg.syncCfg.directionCfg = getDefaultSyncCfg(o.variant);
    cfg.syncCfg.deletionVariant = o.deletion;
    cfg.firstPair.folderPathPhraseLeft = left; cfg.firstPair.folderPathPhraseRight = right;
    Result r;
    try
    {
        WarningDialogs warnings; std::unique_ptr<LockHolder> locks;
        FolderComparison folderCmp = compare(warnings, 2, nullptr, false, false, locks, extractCompareCfg(cfg), cb);
        for (auto& base : asRange(folderCmp)) collect(base, r.plan);
        if (o.beforeSync) o.beforeSync();
        if (o.sync && !folderCmp.empty())
            synchronize(std::chrono::system_clock::now(), false, false, false, o.failSafe, false, extractSyncCfg(cfg), folderCmp, warnings, cb);
    }
    catch (const Cancelled&) { r.cancelled = true; std::cout << "CANCELLED" << std::endl; }
    r.errors = cb.errors; r.warnings = cb.warnings;
    std::cout << "Drive:\n" << fake::dump("ROOT") << std::flush;
    return r;
}
Result run(const Zstring& left, const Zstring& right, const Options& o = {}) { Callback cb; return run(left, right, o, cb); }

Zstring local(const char* name) { stdfs::create_directories(root / name); return Zstring((root / name).c_str()); }

std::string randomData(size_t size) { std::string s(size, 0); uint32_t x = 1; for (char& c : s) { x = x * 1664525 + 1013904223; c = static_cast<char>(x >> 24); } return s; } //gzip can't shrink it

//======================================== tests ========================================

//--- gdrive-1 ---
void failedUploadKeepsForeignFile()
{
    const std::string backup = fake::addFolder("ROOT", "Backup");
    createAccount();
    writeLocal(root / "L/video.bin", randomData(3'000'000), T2024);
    std::string foreignId;
    fake::onUploadProgress = [&](const std::string& name, uint64_t bytes)
    {
        if (foreignId.empty() && name.starts_with("video")) { waitSyncInterval(); foreignId = fake::addFile(backup, "video.bin", "uploaded by another device"); }
    };
    fake::onUploadCommit = [&](const std::string& name) { return name.starts_with("video") ? fake::errorJson(403, "The user's Drive storage quota has been exceeded.") : ""; };
    const Result r = run(local("L"), DRIVE + Zstr("/Backup"));
    expect(!r.errors.empty() && !foreignId.empty(), "test is broken: upload should have failed");
    expect(fake::find(foreignId), "the file of the other device was deleted permanently after *our* upload had failed");
}

void cancelledUploadKeepsForeignFile()
{
    const std::string backup = fake::addFolder("ROOT", "Backup");
    createAccount();
    writeLocal(root / "L/video.bin", randomData(6'000'000), T2024);
    std::string foreignId; Callback cb;
    fake::onUploadProgress = [&](const std::string& name, uint64_t bytes)
    {
        if (foreignId.empty() && name.starts_with("video")) { waitSyncInterval(); foreignId = fake::addFile(backup, "video.bin", "uploaded by another device"); cb.cancel = true; std::this_thread::sleep_for(std::chrono::milliseconds(500)); }
    };
    const Result r = run(local("L"), DRIVE + Zstr("/Backup"), {}, cb);
    expect(r.cancelled && !foreignId.empty(), "test is broken: sync should have been cancelled");
    expect(fake::find(foreignId), "the file of the other device was deleted permanently after the user had stopped *our* upload");
}

//guards the fix: our own file must still be cleaned up if something fails after Google has created it
void ownFileIsCleanedUpAfterLateFailure()
{
    const std::string backup = fake::addFolder("ROOT", "Backup");
    createAccount();
    writeLocal(root / "L/video.bin", "abc", T2024);
    bool dropNow = false, dropped = false;
    fake::onUploadCommit = [&](const std::string& name) { if (name.starts_with("video") && !dropped) { waitSyncInterval(); dropNow = true; } return ""; };
    fake::onRequest = [&](const std::string& request)
    {
        if (dropNow && request == "GET /drive/v3/changes") { dropNow = false; dropped = true; throw SysError(L"network drop"); }
    };
    const Result r = run(local("L"), DRIVE + Zstr("/Backup"));
    expect(dropped && !r.errors.empty(), "test is broken");
    for (const fake::Item& i : fake::items) expect(!i.name.starts_with("video"), "file of a failed copy was not cleaned up: " + i.name);
}

//--- gdrive-2 ---
std::string prepareOverwrite(const std::string& newContent)
{
    const std::string backup = fake::addFolder("ROOT", "Backup");
    const std::string id = fake::addFile(backup, "report.docx", "good old version");
    createAccount();
    writeLocal(root / "L/report.docx", newContent, T2024 + 100000);
    return id;
}
const std::string DB_NAME = ".sync.ffs_db"; //see getDatabaseFilePath() in db_file.cpp
bool oldReportExists() { for (const fake::Item& i : fake::items) if (i.name == "report.docx" && i.content == "good old version" && !fake::isTrashed(i)) return true; return false; }

void unreadableSourceKeepsOldVersion()
{
    prepareOverwrite("new version");
    const Result r = run(local("L"), DRIVE + Zstr("/Backup"), {.beforeSync = [] { ::chmod((root / "L/report.docx").c_str(), 0); }});
    ::chmod((root / "L/report.docx").c_str(), 0600);
    expect(!r.errors.empty(), "test is broken: reading should have failed");
    expect(oldReportExists(), "fail-safe copy: the old version is gone although the source could not be read");
}

void failedUploadKeepsOldVersion()
{
    prepareOverwrite("new version");
    fake::onUploadCommit = [&](const std::string& name) { return name.starts_with("report") ? fake::errorJson(403, "The user's Drive storage quota has been exceeded.") : ""; };
    const Result r = run(local("L"), DRIVE + Zstr("/Backup"), {.deletion = DeletionVariant::recycler});
    expect(!r.errors.empty(), "test is broken: upload should have failed");
    expect(oldReportExists(), "fail-safe copy: the old version is gone (from its folder) although the upload failed");
}

void cancelledUploadKeepsOldVersion()
{
    prepareOverwrite(randomData(6'000'000));
    Callback cb;
    fake::onUploadProgress = [&](const std::string& name, uint64_t) { if (name.starts_with("report")) { cb.cancel = true; std::this_thread::sleep_for(std::chrono::milliseconds(300)); } };
    const Result r = run(local("L"), DRIVE + Zstr("/Backup"), {}, cb);
    expect(r.cancelled, "test is broken: sync should have been cancelled");
    expect(oldReportExists(), "fail-safe copy: the old version is gone although the upload was stopped");
}

//guards the fix: normal overwrite, incl. modification time and no left-overs
void overwriteWorks()
{
    prepareOverwrite("new version");
    const Result r = run(local("L"), DRIVE + Zstr("/Backup"), {.variant = SyncVariant::twoWay});
    expect(r.errors.empty(), "sync failed");
    int files = 0;
    for (const fake::Item& i : fake::items)
        if (i.name == "report.docx") { ++files; expect(i.content == "new version", "wrong content"); expect(i.modifiedTime == "2024-01-02T03:46:40.000Z", "wrong modification time " + i.modifiedTime); }
        else expect(i.mime == gdriveFolderMimeType || i.name == DB_NAME, "left-over: " + i.name);
    expect(files == 1, "wrong number of files");
    for (const fake::Item& i : fake::items) if (i.name == DB_NAME) expect(!i.modifiedTime.starts_with("1970"), "sync.ffs_db got the time stamp 1970");
    const Result r2 = run(local("L"), DRIVE + Zstr("/Backup"), {.variant = SyncVariant::twoWay});
    expect(r2.errors.empty() && r2.has("equal report.docx"), "not equal after sync");
}

void failedDbUploadKeepsOldDb()
{
    const std::string backup = fake::addFolder("ROOT", "Backup");
    createAccount();
    writeLocal(root / "L/a.txt", "a", T2024);
    expect(run(local("L"), DRIVE + Zstr("/Backup"), {.variant = SyncVariant::twoWay}).errors.empty(), "test is broken: first sync failed");
    writeLocal(root / "L/b.txt", "b", T2024);
    fake::onUploadCommit = [&](const std::string& name) { return name.starts_with(".sync") ? fake::errorJson(500, "Internal Error") : ""; };
    expect(!run(local("L"), DRIVE + Zstr("/Backup"), {.variant = SyncVariant::twoWay}).errors.empty(), "test is broken: saving the database should have failed");
    bool found = false;
    for (const fake::Item& i : fake::items) found = found || i.name == DB_NAME;
    fake::onUploadCommit = nullptr;
    stdfs::rename(root / "L/a.txt", root / "a.txt.removed"); //the user deletes a file locally
    const Result r = run(local("L"), DRIVE + Zstr("/Backup"), {.variant = SyncVariant::twoWay});
    expect(found, std::string("the old sync.ffs_db is gone although the new one could not be saved") + (r.has("create-left a.txt") ? "; next sync brings back a deleted file" : ""));
}

//the old version is gone after a failed or cancelled upload (see KNOWN_ISSUES), but the next sync must repair everything
void nextSyncRepairs(SyncVariant variant, bool cancelUpload)
{
    fake::addFolder("ROOT", "Backup");
    createAccount();
    writeLocal(root / "L/report.docx", "version 1", T2024);
    writeLocal(root / "L/other.txt", "other", T2024);
    expect(run(local("L"), DRIVE + Zstr("/Backup"), {.variant = variant}).errors.empty(), "test is broken: first sync failed");

    const std::string newContent = randomData(6'000'000);
    writeLocal(root / "L/report.docx", newContent, T2024 + 100000);
    Callback cb;
    if (cancelUpload)
        fake::onUploadProgress = [&](const std::string& name, uint64_t) { if (name.starts_with("report")) { cb.cancel = true; std::this_thread::sleep_for(std::chrono::milliseconds(300)); } };
    else
        fake::onUploadCommit = [&](const std::string& name) { return name.starts_with("report") ? fake::errorJson(403, "The user's Drive storage quota has been exceeded.") : ""; };
    const Result r = run(local("L"), DRIVE + Zstr("/Backup"), {.variant = variant}, cb);
    expect(cancelUpload ? r.cancelled : !r.errors.empty(), "test is broken: upload should have failed");
    fake::onUploadProgress = nullptr; fake::onUploadCommit = nullptr;
    expect(readLocal(root / "L/report.docx") == newContent, "the local file was changed by the failed sync");

    waitSyncInterval();
    restartFreeFileSync();
    const Result r2 = run(local("L"), DRIVE + Zstr("/Backup"), {.variant = variant});
    expect(readLocal(root / "L/report.docx") == newContent, "the next sync has deleted or changed the local file, the only copy");
    int reports = 0;
    for (const fake::Item& i : fake::items)
        if (i.name == "report.docx") { ++reports; expect(i.content == newContent && !fake::isTrashed(i), "wrong file on Drive"); }
        else expect(i.mime == gdriveFolderMimeType || i.name == DB_NAME || i.name == "other.txt", "left-over: " + i.name);
    expect(reports == 1, "the next sync did not upload the new version exactly once: " + std::to_string(reports));
    expect(r2.errors.empty(), "the next sync reported an error");
    expect(run(local("L"), DRIVE + Zstr("/Backup"), {.variant = variant}).has("equal report.docx"), "not equal after sync");
}
void nextSyncRepairsFailedUpload         () { nextSyncRepairs(SyncVariant::mirror, false); }
void nextSyncRepairsCancelledUpload      () { nextSyncRepairs(SyncVariant::mirror, true ); }
void nextSyncRepairsFailedUploadTwoWay   () { nextSyncRepairs(SyncVariant::twoWay, false); }
void nextSyncRepairsCancelledUploadTwoWay() { nextSyncRepairs(SyncVariant::twoWay, true ); }

//Google Docs can be copied by Google within the same account, but not downloaded => don't demand read access before overwriting
void overwriteWithinAccountNeedsNoDownload()
{
    const std::string a = fake::addFolder("ROOT", "A"), b = fake::addFolder("ROOT", "B");
    fake::add({.name = "doc", .mime = fake::GOOGLE_DOC, .content = "new version", .modifiedTime = "2024-06-01T00:00:00.000Z", .parent = a});
    fake::add({.name = "doc", .mime = fake::GOOGLE_DOC, .content = "old", .parent = b});
    createAccount();
    const Result r = run(DRIVE + Zstr("/A"), DRIVE + Zstr("/B"));
    expect(r.errors.empty() && r.has("overwrite-right doc"), "sync failed");
    int files = 0;
    for (const fake::Item& i : fake::items) if (i.parent == b && i.name == "doc") { ++files; expect(i.content == "new version", "wrong content"); }
    expect(files == 1, "wrong number of files");
}

//the start of the source is downloaded before the old target is deleted; big files: that download is aborted
void overwriteLocalWithoutTempFile()
{
    const std::string data = fake::addFolder("ROOT", "Data"), big = randomData(6'000'000);
    fake::addFile(data, "big.bin", big, "2024-06-01T00:00:00.000Z"); fake::addFile(data, "empty.txt", "", "2024-06-01T00:00:00.000Z");
    fake::add({.name = "unreadable.gdoc", .mime = fake::GOOGLE_DOC, .modifiedTime = "2024-06-01T00:00:00.000Z", .parent = data});
    createAccount();
    for (const char* name : {"big.bin", "empty.txt", "unreadable.gdoc"}) writeLocal(root / "R" / name, "old", T2024);
    const Result r = run(DRIVE + Zstr("/Data"), local("R"), {.failSafe = false});
    expect(r.errors.size() == 1 && readLocal(root / "R/unreadable.gdoc") == "old", "the old version was deleted although the source can't be downloaded");
    expect(readLocal(root / "R/big.bin") == big && readLocal(root / "R/empty.txt").empty(), "wrong content");
}

//--- gdrive-3 ---
void shortcutToSharedDriveSeesChanges()
{
    fake::sharedDrives = {{"DRIVE-X", "Company"}};
    const std::string team = fake::addFolder("DRIVE-X", "Team");
    const std::string plan = fake::addFile(team, "plan.txt", "v1");
    fake::addFile(team, "old.txt", "old");
    fake::add({.name = "Team", .mime = gdriveShortcutMimeType, .parent = "ROOT", .targetId = team});
    createAccount();
    const Zstring path = DRIVE + Zstr("/Team");
    expect(run(path, local("R")).errors.empty(), "test is broken");
    //colleagues work in the shared drive:
    fake::addFile(team, "new.txt", "new");
    { std::lock_guard dummy(fake::mtx); fake::find(plan)->content = "version 2"; fake::find(plan)->modifiedTime = "2024-06-01T00:00:00.000Z"; fake::log(*fake::find(plan)); }
    waitSyncInterval();
    restartFreeFileSync();
    const Result direct = run(DRIVE + Zstr(":Company/Team"), local("R"), {.sync = false});
    expect(direct.has("create-right new.txt") && direct.has("overwrite-right plan.txt"), "test is broken: access via shared drive should see the changes");
    const Result r = run(path, local("R"), {.sync = false});
    expect(r.has("create-right new.txt") && r.has("overwrite-right plan.txt"), "changes made in the shared drive are not seen via the shortcut in My Drive (even after restart)");
}

//--- gdrive-4 ---
void deletionDuringFirstListingIsSeen()
{
    const std::string backup = fake::addFolder("ROOT", "Backup");
    const std::string x = fake::addFile(backup, "x.txt", "x");
    createAccount();
    writeLocal(root / "L/x.txt", "x", T2024);
    bool done = false;
    fake::onAfterListing = [&](const std::string& request)
    {
        if (!done && request.find(backup) != std::string::npos) { done = true; waitSyncInterval(); fake::removeForever(x); }
    };
    run(local("L"), DRIVE + Zstr("/Backup"), {.sync = false});
    expect(done && !fake::find(x), "test is broken");
    waitSyncInterval();
    restartFreeFileSync();
    const Result r = run(local("L"), DRIVE + Zstr("/Backup"));
    expect(r.has("create-right x.txt") && !r.has("equal x.txt"), "file does not exist on Drive, but is reported as 'equal' in all later runs");
}

//buffer files of version 5 may contain files that don't exist anymore: discard the state, but keep the login
void oldBufferFileIsDiscarded()
{
    const std::string backup = fake::addFolder("ROOT", "Backup");
    const std::string x = fake::addFile(backup, "x.txt", "x");
    createAccount();
    writeLocal(root / "L/x.txt", "x", T2024);
    expect(run(local("L"), DRIVE + Zstr("/Backup"), {.sync = false}).has("equal x.txt"), "test is broken");
    gdriveTeardown();

    std::erase_if(fake::items, [&](const fake::Item& i) { return i.id == x; }); //gone without change notification
    const Zstring dbPath((root / "GoogleDrive" / (std::string(EMAIL) + ".db")).c_str());
    std::string buf = getFileContent(dbPath, nullptr);
    const int32_t version = 5;
    std::memcpy(buf.data() + sizeof(DB_FILE_DESCR), &version, sizeof(version));
    setFileContent(dbPath, buf, nullptr);

    startSession();
    const Result r = run(local("L"), DRIVE + Zstr("/Backup"), {.sync = false});
    expect(r.has("create-right x.txt") && r.errors.empty(), "outdated state of the old buffer file was used");
}

//guards the fix: no endless conflicts after our own deletion
void ownDeletionDoesNotConfuseBuffer()
{
    const std::string backup = fake::addFolder("ROOT", "Backup");
    fake::addFile(backup, "x.txt", "x"); fake::addFile(backup, "y.txt", "y");
    createAccount();
    writeLocal(root / "L/y.txt", "y", T2024);
    expect(run(local("L"), DRIVE + Zstr("/Backup")).has("delete-right x.txt"), "test is broken");
    waitSyncInterval();
    writeLocal(root / "L/x.txt", "x2", T2024 + 50);
    expect(run(local("L"), DRIVE + Zstr("/Backup")).has("create-right x.txt"), "x.txt not created");
    const Result r = run(local("L"), DRIVE + Zstr("/Backup"));
    expect(r.has("equal x.txt") && r.has("equal y.txt") && r.errors.empty(), "wrong state");
}

//--- gdrive-5 ---
void duplicateFileNamesAreReported()
{
    const std::string backup = fake::addFolder("ROOT", "Data");
    fake::addFile(backup, "notes.txt", "first file, exists only on Drive");
    fake::addFile(backup, "notes.txt", "second");
    fake::addFile(backup, "z.txt", "z");
    createAccount();
    writeLocal(root / "R/notes.txt", "second", T2024);
    const Result r = run(DRIVE + Zstr("/Data"), local("R"));
    expect(!r.errors.empty() || !r.warnings.empty(), "two different files with the same name: one is ignored without any message");
    expect(readLocal(root / "R/z.txt") == "z", "other files of the folder should still be synchronized");
}

//--- gdrive-6 ---
void trashedStarredFolder(bool notifyChildren)
{
    fake::notifyChildrenOfTrashedFolder = notifyChildren;
    const std::string projects = fake::addFolder("ROOT", "Projects", true /*starred*/);
    for (int i = 0; i < 5; ++i) fake::addFile(projects, "f" + std::to_string(i) + ".txt", "x");
    createAccount();
    expect(run(DRIVE + Zstr(":Projects"), local("R")).errors.empty(), "test is broken");
    fake::trash(projects);
    waitSyncInterval();
    const Result r = run(DRIVE + Zstr(":Projects"), local("R"));
    expect(readLocal(root / "R/f0.txt") == "x", "the trashed base folder is treated as existing and empty: all local files were deleted");
    expect(!r.errors.empty() || !r.warnings.empty(), "the trashed base folder is treated as existing (old content), without any message");
}
void trashedStarredFolderIsMissing1() { trashedStarredFolder(true); }
void trashedStarredFolderIsMissing2() { trashedStarredFolder(false); }

//--- gdrive-7 ---
void separatorInNameHitsNoOtherFile()
{
    const std::string backup = fake::addFolder("ROOT", "Backup");
    const std::string folder = fake::addFolder(backup, "2024");
    const std::string good   = fake::addFile(folder, "01.pdf", "good");
    fake::addFile(backup, "2024/01.pdf", "loose");
    createAccount();
    writeLocal(root / "L/2024/01.pdf", "good", T2024);
    run(local("L"), DRIVE + Zstr("/Backup"));
    expect(fake::find(good), "deleting '2024/01.pdf' (one name) has deleted the file 01.pdf in folder 2024");
}

void separatorInNameIsReported()
{
    const std::string backup = fake::addFolder("ROOT", "Backup");
    const std::string loose  = fake::addFile(backup, "24/7 support.txt", "loose");
    fake::addFile(backup, "a.txt", "a");
    createAccount();
    writeLocal(root / "L/a.txt", "a", T2024);
    const Result r = run(local("L"), DRIVE + Zstr("/Backup"));
    expect(!fake::find(loose) || !r.errors.empty(), "deletion of '24/7 support.txt' is reported as success, but it still exists");
}

//related: Drive allows an item with the name ".."
void dotDotNameStaysInsideBaseFolder()
{
    const std::string data = fake::addFolder("ROOT", "Data");
    const std::string up   = fake::addFolder(data, "..");
    fake::addFile(up, "evil.txt", "written outside of the base folder");
    createAccount();
    run(DRIVE + Zstr("/Data"), local("base/R"));
    expect(readLocal(root / "base/evil.txt") == "<missing>", "folder '..' on Drive: file was written outside of the local base folder");
}

const std::vector<std::pair<std::string, void(*)()>> TESTS
{
#define T(f) {#f, f}
    T(failedUploadKeepsForeignFile), T(cancelledUploadKeepsForeignFile), T(ownFileIsCleanedUpAfterLateFailure),
    T(unreadableSourceKeepsOldVersion), T(failedUploadKeepsOldVersion), T(cancelledUploadKeepsOldVersion), T(overwriteWorks), T(failedDbUploadKeepsOldDb),
    T(nextSyncRepairsFailedUpload), T(nextSyncRepairsCancelledUpload), T(nextSyncRepairsFailedUploadTwoWay), T(nextSyncRepairsCancelledUploadTwoWay),
    T(overwriteWithinAccountNeedsNoDownload), T(overwriteLocalWithoutTempFile),
    T(shortcutToSharedDriveSeesChanges),
    T(deletionDuringFirstListingIsSeen), T(oldBufferFileIsDiscarded), T(ownDeletionDoesNotConfuseBuffer),
    T(duplicateFileNamesAreReported),
    T(trashedStarredFolderIsMissing1), T(trashedStarredFolderIsMissing2),
    T(separatorInNameHitsNoOtherFile), T(separatorInNameIsReported), T(dotDotNameStaysInsideBaseFolder),
#undef T
};

//these tests are right and the engine is wrong, but it stays like this for now: a failure is printed as "KNOWN" and doesn't count
const std::map<std::string, std::string> KNOWN_ISSUES
{
    {"failedUploadKeepsOldVersion",     "Google Drive can't replace a file by path: old version is deleted before the upload"},
    {"cancelledUploadKeepsOldVersion",  "Google Drive can't replace a file by path: old version is deleted before the upload"},
    {"failedDbUploadKeepsOldDb",        "Google Drive can't replace a file by path: old sync.ffs_db is deleted before the upload"},
    {"shortcutToSharedDriveSeesChanges", "changes in a shared drive are not tracked for a shortcut in My Drive"},
};
}

int main(int argc, char* argv[])
{
    const std::string name = argc > 1 ? argv[1] : "--list";
    for (const auto& [testName, f] : TESTS)
        if (name == "--list") std::cout << testName << '\n';
        else if (name == testName)
        {
            const char* base = ::getenv("FFS_TEST_BASE");
            if (!base) { std::cerr << "FFS_TEST_BASE is not set\n"; return 3; }
            for (int n = 0; ; ++n) if (root = stdfs::path(base) / ("gdrive-" + name + '-' + std::to_string(n)); !stdfs::exists(root)) break;
            stdfs::create_directories(root);
            int rc = 0;
            const auto itKnown = KNOWN_ISSUES.find(name);
            try
            {
                f();
                if (itKnown == KNOWN_ISSUES.end()) std::cout << "PASS " << name << std::endl;
                else { rc = 1; std::cout << "UNEXPECTED PASS " << name << ": fixed? then remove it from KNOWN_ISSUES" << std::endl; }
            }
            catch (const TestFailed& e)
            {
                if (e.msg.starts_with("test is broken") || itKnown == KNOWN_ISSUES.end()) { rc = e.msg.starts_with("test is broken") ? 3 : 1; std::cout << "FAIL " << name << ": " << e.msg << std::endl; }
                else std::cout << "KNOWN  " << name << ": " << itKnown->second << "\n       " << e.msg << std::endl;
            }
            catch (const FileError& e) { rc = 3; std::cout << "EXCEPTION " << u8(e.toString()) << std::endl; }
            catch (const SysError&  e) { rc = 3; std::cout << "EXCEPTION " << u8(e.toString()) << std::endl; }
            catch (const std::exception& e) { rc = 3; std::cout << "EXCEPTION " << e.what() << std::endl; }
            std::cout.flush();
            ::_exit(rc); //skip static destruction: background threads
        }
    return name == "--list" ? 0 : 3;
}
