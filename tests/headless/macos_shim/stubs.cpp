//Replacements for the few engine dependencies that are GUI-, network- or Linux-kernel-specific. Test builds only.
#include <zen/sys_info.h>
#include <zen/sys_error.h>
#include <zen/process_priority.h>
#include <zen/recycler.h>
#include <zen/file_access.h>
#include <zen/file_path.h>
#include <zen/guid.h>
#include <FreeFileSync/Source/afs/concrete.h>
#include <FreeFileSync/Source/afs/native.h>
#include <cstdlib>
#include <cstring>
#include <mach-o/dyld.h>

using namespace zen;
using namespace fff;

std::wstring zen::formatSystemError(const std::string& functionName, const std::wstring& errorCode, const std::wstring& errorMsg)
{
    return errorCode + L" [" + utfTo<std::wstring>(functionName) + L"] " + errorMsg;
}
std::wstring zen::formatSystemError(const std::string& functionName, ErrorCode ec)
{
    return formatSystemError(functionName, L"errno " + numberTo<std::wstring>(ec), getSystemErrorDescription(ec));
}
std::wstring zen::formatGlibError(const std::string& functionName, GError* error) { return utfTo<std::wstring>(functionName); }
std::wstring zen::getSystemErrorDescription(ErrorCode ec) { return utfTo<std::wstring>(::strerror(ec)); }

//--- sys_info.cpp ---
static Zstring envOr(const char* name, const char* def) { const char* v = ::getenv(name); return v ? v : def; }
Zstring zen::getLoginUser() { return envOr("FFS_TEST_USER", "tester"); }
Zstring zen::getHostName () { return envOr("FFS_TEST_HOST", "testhost"); }
Zstring zen::getProcessPath()
{
    char buf[4096]; uint32_t size = sizeof(buf);
    if (::_NSGetExecutablePath(buf, &size) != 0) throw FileError(L"_NSGetExecutablePath");
    return buf;
}
Zstring zen::getUserHome()          { return envOr("FFS_TEST_ROOT", "/nonexistent"); }
Zstring zen::getUserDownloadsPath() { return getUserHome(); }
Zstring zen::getUserDataPath()      { return getUserHome(); }
std::wstring zen::getOsDescription() { return L"test"; }
ComputerModel zen::getComputerModel() { return {}; }
bool zen::runningElevated() { return false; }

//--- process_priority.cpp ---
struct SetProcessPriority::Impl {};
SetProcessPriority::SetProcessPriority(ProcessPriority) {}
SetProcessPriority::~SetProcessPriority() {}

//--- recycler.cpp: NEVER touch the real Trash. FFS_TEST_TRASH=<dir> | "unavailable" | "fail"
void zen::moveToRecycleBin(const Zstring& itemPath)
{
    const Zstring trash = envOr("FFS_TEST_TRASH", "unavailable");
    if (trash == Zstr("unavailable")) throw RecycleBinUnavailable(L"test: recycle bin not available for " + utfTo<std::wstring>(itemPath));
    if (trash == Zstr("fail"))        throw FileError(L"test: recycle bin failed for " + utfTo<std::wstring>(itemPath));
    const Zstring target = appendPath(trash, getItemName(itemPath) + Zstr('.') + printNumber<Zstring>("%08x", static_cast<unsigned int>(::arc4random())));
    if (::rename(itemPath.c_str(), target.c_str()) != 0)
        THROW_LAST_FILE_ERROR(L"test: recycle bin rename failed", "rename");
}

//--- stand-in for FTP/SFTP/Google Drive: a different device type without permissions and without native path, which stores its files in a local folder
namespace
{
class RemoteLikeDevice : public AbstractFileSystem
{
public:
    RemoteLikeDevice(const AfsDevice& local, bool cloud) : local_(local), cloud_(cloud) {}

private:
    using AFS = AbstractFileSystem;
    AbstractPath loc(const AfsPath& p) const { return AbstractPath(local_, p); }
    static AbstractPath loc(const AbstractPath& p) { return static_cast<const RemoteLikeDevice&>(p.afsDevice.ref()).loc(p.afsPath); }
    Zstring prefix() const { return cloud_ ? "cloud:" : "remote:"; }

    Zstring getInitPathPhrase(const AfsPath& p) const override { return prefix() + AFS::getInitPathPhrase(loc(p)); }
    std::vector<Zstring> getPathPhraseAliases(const AfsPath& p) const override { return {getInitPathPhrase(p)}; }
    std::wstring getDisplayPath(const AfsPath& p) const override { return utfTo<std::wstring>(prefix()) + AFS::getDisplayPath(loc(p)); }
    bool isNullFileSystem() const override { return false; }
    std::weak_ordering compareDeviceSameAfsType(const AbstractFileSystem& rhs) const override
    {
        const auto& r = static_cast<const RemoteLikeDevice&>(rhs);
        if (const auto cmp = cloud_ <=> r.cloud_; cmp != 0) return cmp;
        return local_ <=> r.local_;
    }
    ItemType getItemType(const AfsPath& p) const override { return AFS::getItemType(loc(p)); }
    std::optional<ItemType> getItemTypeIfExists(const AfsPath& p) const override { return AFS::getItemTypeIfExists(loc(p)); }
    void createFolderPlain (const AfsPath& p) const override { AFS::createFolderPlain (loc(p)); }
    void removeFilePlain   (const AfsPath& p) const override { AFS::removeFilePlain   (loc(p)); }
    void removeSymlinkPlain(const AfsPath& p) const override { AFS::removeSymlinkPlain(loc(p)); }
    void removeFolderPlain (const AfsPath& p) const override { AFS::removeFolderPlain (loc(p)); }
    void removeFolderIfExistsRecursion(const AfsPath& p, const std::function<void(const std::wstring&)>& onFile,
                                       const std::function<void(const std::wstring&)>& onLink, const std::function<void(const std::wstring&)>& onFolder) const override
    { AFS::removeFolderIfExistsRecursion(loc(p), onFile, onLink, onFolder); }
    AbstractPath getSymlinkResolvedPath(const AfsPath& p) const override { throw FileError(L"test: symlinks not supported"); }
    bool equalSymlinkContentForSameAfsType(const AfsPath&, const AbstractPath&) const override { throw FileError(L"test: symlinks not supported"); }
    std::unique_ptr<InputStream> getInputStream(const AfsPath& p) const override { return AFS::getInputStream(loc(p)); }

    struct OutStream : public OutputStreamImpl
    {
        explicit OutStream(std::unique_ptr<OutputStream>&& s) : s_(std::move(s)) {}
        size_t getBlockSize() override { return s_->getBlockSize(); }
        size_t tryWrite(const void* buf, size_t n, const IoCallback& cb) override { return s_->tryWrite(buf, n, cb); }
        FinalizeResult finalize(const IoCallback& cb) override { return s_->finalize(cb); }
        std::unique_ptr<OutputStream> s_;
    };
    std::unique_ptr<OutputStreamImpl> getOutputStream(const AfsPath& p, std::optional<uint64_t> size, std::optional<time_t> modTime) const override
    { return std::make_unique<OutStream>(AFS::getOutputStream(loc(p), size, modTime)); }

    void traverseFolderRecursive(const TraverserWorkload& wl, size_t parallelOps) const override { AFS::traverseFolderRecursive(local_, wl, parallelOps); }
    bool supportsPermissions(const AfsPath&) const override { return false; }
    void moveAndRenameItemForSameAfsType(const AfsPath& from, const AbstractPath& to) const override { AFS::moveAndRenameItem(loc(from), loc(to)); }
    FileCopyResult copyFileForSameAfsType(const AfsPath& from, const StreamAttributes& attr, const AbstractPath& to, bool, const IoCallback& cb) const override
    { return copyFileAsStream(from, attr, to, cb); }
    std::optional<FileError> copyNewFolderForSameAfsType(const AfsPath&, const AbstractPath& to, bool) const override { AFS::createFolderPlain(to); return std::nullopt; }
    void copySymlinkForSameAfsType(const AfsPath&, const AbstractPath&, bool) const override { throw FileError(L"test: symlinks not supported"); }
    FileIconHolder getFileIcon      (const AfsPath&, int) const override { return {}; }
    ImageHolder    getThumbnailImage(const AfsPath&, int) const override { return {}; }
    void authenticateAccess(const RequestPasswordFun&) const override {}
    bool hasNativeTransactionalCopy() const override { return cloud_; }
    int64_t getFreeDiskSpace(const AfsPath&) const override { return -1; }
    std::unique_ptr<RecycleSession> createRecyclerSession(const AfsPath&) const override { throw RecycleBinUnavailable(L"test: no recycle bin"); }
    void moveToRecycleBin(const AfsPath&) const override { throw RecycleBinUnavailable(L"test: no recycle bin"); }

    const AfsDevice local_;
    const bool cloud_; //like Google Drive: hasNativeTransactionalCopy()
};
}

//--- afs/concrete.cpp: native paths, "remote:<local path>", "cloud:<local path>", and FTP in a FFS_BUILD_FTP=1 build ---
#ifndef ZEN_TEST_OWN_CONCRETE_AFS //e.g. gdrive_test.cpp has its own
#ifdef FFS_TEST_FTP
#include <FreeFileSync/Source/afs/ftp.h>
void fff::initAfs(const AfsConfig&) { ftpInit(); }
void fff::teardownAfs() { ftpTeardown(); }
#include <zen/http.h>
std::wstring zen::formatHttpError(int httpStatus) { return L"HTTP status " + numberTo<std::wstring>(httpStatus); } //needed by curl_wrap.cpp, not used for FTP
#else
void fff::initAfs(const AfsConfig&) {}
void fff::teardownAfs() {}
#endif
AbstractPath fff::getNullPath() { return createItemPathNativeNoFormatting(Zstring()); }
AbstractPath fff::createAbstractPath(const Zstring& phrase)
{
    for (const bool cloud : {false, true})
        if (const Zstring prefix = cloud ? "cloud:" : "remote:"; startsWith(phrase, prefix))
        {
            const AbstractPath local = createItemPathNative(afterFirst(phrase, prefix, IfNotFoundReturn::none));
            return AbstractPath(makeSharedRef<RemoteLikeDevice>(local.afsDevice, cloud), local.afsPath);
        }
#ifdef FFS_TEST_FTP
    if (acceptsItemPathPhraseFtp(phrase)) return createItemPathFtp(phrase);
#endif
    return createItemPathNative(phrase);
}
#endif

//--- base/icon_loader.cpp: declarations come from macos_shim/icon_loader_stub.h ---
#include "icon_loader_stub.h"
zen::FileIconHolder fff::getIconByTemplatePath(const Zstring&, int) { return {}; }
zen::FileIconHolder fff::getFileIcon(const Zstring&, int) { return {}; }
zen::ImageHolder    fff::getThumbnailImage(const Zstring&, int) { return {}; }
