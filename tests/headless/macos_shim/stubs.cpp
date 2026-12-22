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

//--- afs/concrete.cpp: native paths only, plus FTP in a FFS_BUILD_FTP=1 build ---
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
#ifdef FFS_TEST_FTP
    if (acceptsItemPathPhraseFtp(phrase)) return createItemPathFtp(phrase);
#endif
    return createItemPathNative(phrase);
}

//--- base/icon_loader.cpp: declarations come from macos_shim/icon_loader_stub.h ---
#include "icon_loader_stub.h"
zen::FileIconHolder fff::getIconByTemplatePath(const Zstring&, int) { return {}; }
zen::FileIconHolder fff::getFileIcon(const Zstring&, int) { return {}; }
zen::ImageHolder    fff::getThumbnailImage(const Zstring&, int) { return {}; }
