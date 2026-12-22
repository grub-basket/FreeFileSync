// *****************************************************************************
// * This file is part of the FreeFileSync project. It is distributed under    *
// * GNU General Public License: https://www.gnu.org/licenses/gpl-3.0          *
// * Copyright (C) Zenju (zenju AT freefilesync DOT org) - All Rights Reserved *
// *****************************************************************************
#pragma once

#include <chrono>
#include <functional>
#include <zen/zstring.h>
#include <zen/file_error.h>

namespace rts
{
DEFINE_NEW_FILE_ERROR(ErrorCommandCancelled) //stopped by the user, or by FreeFileSync at the first error => automatic retry, but not soon

void monitorDirectories(const std::vector<Zstring>& folderPathPhrases,
                        //non-formatted paths that yet require call to getFormattedDirectoryName(); empty directories must be checked by caller!
                        std::chrono::seconds delay,
                        const std::function<void(const Zstring& changedItemPath, const std::wstring& actionName)>& executeExternalCommand, //throw FileError, ErrorCommandCancelled
                        const std::function<void(const Zstring* missingFolderPath)>& requestUiUpdate, //either waiting for change notifications or at least one folder is missing
                        const std::function<bool(const std::wstring& msg         )>& reportError, //automatically retries after return! return true: user wants to run the failed command again right now
                        std::chrono::milliseconds cbInterval);
}
