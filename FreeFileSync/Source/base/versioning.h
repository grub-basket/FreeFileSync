// *****************************************************************************
// * This file is part of the FreeFileSync project. It is distributed under    *
// * GNU General Public License: https://www.gnu.org/licenses/gpl-3.0          *
// * Copyright (C) Zenju (zenju AT freefilesync DOT org) - All Rights Reserved *
// *****************************************************************************
#pragma once

#include <functional>
#include <map>
#include <zen/thread.h>
#include <zen/time.h>
#include <zen/file_error.h>
#include "structures.h"
#include "algorithm.h"
#include "../afs/abstract.h"

namespace fff
{
/* e.g. move C:\Source\subdir\Sample.txt -> D:\Revisions\subdir\Sample.txt 2012-05-15 131513.txt
    scheme: <revisions directory>\<relpath>\<filename>.<ext> YYYY-MM-DD HHMMSS.<ext>

    - ignores missing source files/dirs
    - creates missing intermediate directories
    - does not create empty directories
    - handles symlinks
    - multi-threading: internally synchronized
    - replaces already existing target files (supports retry), but never a version that was created during the current sync:
        see VersionPathRegistry                 */

//remember version paths used during current sync: the same path might be requested again, e.g.
// - multiple folder pairs sharing a versioning folder
// - names differing only in case + case-insensitive versioning folder
class VersionPathRegistry //multi-threaded access: internally synchronized!
{
public:
    VersionPathRegistry() {}

    struct Reservation
    {
        bool isNew = false; //otherwise: retry after error
        std::vector<AbstractPath> otherPaths; //reserved for other items: equal except for upper/lower case
    };
    Reservation reserve(const AbstractPath& versionPath, const AbstractPath& sourcePath);

    //path won't be used: [!] don't block retry of the item that reserved it first
    void release(const AbstractPath& versionPath, const AbstractPath& sourcePath);

    //version is complete: not available anymore, not even for a later item with same source path
    void finalize(const AbstractPath& versionPath, const AbstractPath& sourcePath);

private:
    VersionPathRegistry           (const VersionPathRegistry&) = delete;
    VersionPathRegistry& operator=(const VersionPathRegistry&) = delete;

    struct Entry
    {
        AbstractPath versionPath;
        std::optional<AbstractPath> sourcePath; //empty after finalize()
    };
    zen::Protected<std::map<std::pair<AfsDevice, ZstringNoCase /*device-relative path*/>, std::vector<Entry>>> entries_;
};


class FileVersioner
{
public:
    FileVersioner(const AbstractPath& versioningFolderPath, //throw FileError
                  VersioningStyle versioningStyle,
                  time_t syncStartTime,
                  VersionPathRegistry& versionPaths /*bound: one instance per sync, shared by all folder pairs*/) :
        versioningFolderPath_(versioningFolderPath),
        versioningStyle_(versioningStyle),
        syncStartTime_(syncStartTime),
        versionPaths_(versionPaths)
    {
        using namespace zen;

        if (AbstractFileSystem::isNullPath(versioningFolderPath_))
            throw std::logic_error(std::string(__FILE__) + '[' + numberTo<std::string>(__LINE__) + "] Contract violation!");

        if (const Zstring timeStamp = getTimeStamp(0);
            timeStamp.size() != 17) //formatTime() returns empty string on error; unexpected length: e.g. problem in year 10,000!
            throw FileError(_("Unable to create time stamp for versioning:") + L" \"" + utfTo<std::wstring>(timeStamp) + L'"');
    }

    //multi-threaded access: internally synchronized!
    void revisionFile(const FileDescriptor& fileDescr, //throw FileError, X
                      const Zstring& relativePath,
                      //called frequently if move has to revert to copy + delete => see zen::copyFile for limitations when throwing exceptions!
                      const zen::IoCallback& notifyUnbufferedIO /*throw X*/) const;

    void revisionSymlink(const AbstractPath& linkPath, const Zstring& relativePath) const; //throw FileError

    void revisionFolder(const AbstractPath& folderPath, const Zstring& relPath, //throw FileError, X
                        const std::function<void(const std::wstring& displayPathFrom, const std::wstring& displayPathTo)>& onBeforeFileMove,   /*throw X*/
                        const std::function<void(const std::wstring& displayPathFrom, const std::wstring& displayPathTo)>& onBeforeFolderMove, /*throw X*/
                        //called frequently if move has to revert to copy + delete => see zen::copyFile for limitations when throwing exceptions!
                        const zen::IoCallback& notifyUnbufferedIO /*throw X*/) const;

private:
    FileVersioner           (const FileVersioner&) = delete;
    FileVersioner& operator=(const FileVersioner&) = delete;

    void checkPathConflict(const AbstractPath& itemPath, const Zstring& relativePath) const; //throw FileError

    void revisionFileImpl(const FileDescriptor& fileDescr, const Zstring& relativePath, //throw FileError, X
                          const std::function<void(const std::wstring& displayPathFrom, const std::wstring& displayPathTo)>& onBeforeMove,
                          const zen::IoCallback& notifyUnbufferedIO) const;

    void revisionSymlinkImpl(const AbstractPath& linkPath, const Zstring& relativePath, //throw FileError
                             const std::function<void(const std::wstring& displayPathFrom, const std::wstring& displayPathTo)>& onBeforeMove) const;

    void revisionFolderImpl(const AbstractPath& folderPath, const Zstring& relativePath,
                            const std::function<void(const std::wstring& displayPathFrom, const std::wstring& displayPathTo)>& onBeforeFileMove,
                            const std::function<void(const std::wstring& displayPathFrom, const std::wstring& displayPathTo)>& onBeforeFolderMove,
                            const zen::IoCallback& notifyUnbufferedIO) const; //throw FileError, X

    Zstring getTimeStamp(int secondsOffset) const //e.g. "2012-05-15 131513"
    { return zen::formatTime(Zstr("%Y-%m-%d %H%M%S"), zen::getLocalTime(syncStartTime_ + secondsOffset)); }

    AbstractPath generateVersionedPath(const Zstring& relativePath, int secondsOffset) const;

    struct VersionTarget
    {
        AbstractPath path;
        std::optional<AbstractFileSystem::ItemType> existingType; //old version to be replaced
    };
    VersionTarget reserveVersionedPath(const AbstractPath& sourcePath, const Zstring& relativePath) const; //throw FileError

    const AbstractPath versioningFolderPath_;
    const VersioningStyle versioningStyle_;
    const time_t syncStartTime_;
    VersionPathRegistry& versionPaths_;
};

//--------------------------------------------------------------------------------

struct VersioningLimitFolder
{
    AbstractPath versioningFolderPath;
    int versionMaxAgeDays = 0; //<= 0 := no limit
    int versionCountMin   = 0; //only used if versionMaxAgeDays > 0 => < versionCountMax (if versionCountMax > 0)
    int versionCountMax   = 0; //<= 0 := no limit
};
std::weak_ordering operator<=>(const VersioningLimitFolder& lhs, const VersioningLimitFolder& rhs);


void applyVersioningLimit(const std::set<VersioningLimitFolder>& folderLimits,
                          PhaseCallback& callback /*throw X*/);


namespace impl //declare for unit tests:
{
std::pair<time_t, Zstring> parseVersionedFileName  (const Zstring& fileName);
time_t                     parseVersionedFolderName(const Zstring& folderName);
}
}
