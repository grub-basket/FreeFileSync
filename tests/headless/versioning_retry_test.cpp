/*  Archive files in a given order with one FileVersioner, like the worker threads of a sync do: an attempt may fail and be repeated later.

    versioning_retry_test <versioning folder> replace|file <step> ...
      "<source file>:<relative path>"   archive the file, prints "ok" or "error"
      "chmod:<octal mode>:<path>"       make a step fail, or work again               */
#include <iostream>
#include <sys/stat.h>
#include <FreeFileSync/Source/afs/concrete.h>
#include <FreeFileSync/Source/base/versioning.h>

using namespace zen;
using namespace fff;


int main(int argc, char* argv[])
{
    if (argc < 4) return 3;
    VersionPathRegistry versionPaths;
    const FileVersioner versioner(createAbstractPath(argv[1]), std::string(argv[2]) == "file" ? VersioningStyle::timestampFile : VersioningStyle::replace,
                                  1700000000 /*syncStartTime*/, versionPaths);

    for (int i = 3; i < argc; ++i)
    {
        const std::string step = argv[i];
        if (step.starts_with("chmod:"))
        {
            const size_t pos = step.find(':', 6);
            if (::chmod(step.c_str() + pos + 1, std::stoi(step.substr(6, pos - 6), nullptr, 8)) != 0) return 3;
            continue;
        }
        const size_t pos = step.rfind(':');
        const std::string source = step.substr(0, pos);
        struct stat info = {};
        if (::stat(source.c_str(), &info) != 0) return 3;
        try
        {
            versioner.revisionFile({createAbstractPath(source.c_str()), {info.st_mtime, static_cast<uint64_t>(info.st_size), 0 /*filePrint*/, false /*isFollowedSymlink*/}},
                                   step.substr(pos + 1).c_str(), nullptr); //throw FileError
            std::cout << "ok" << std::endl;
        }
        catch (const FileError& e) { std::cout << "error" << std::endl; std::cerr << utfTo<std::string>(e.toString()) << std::endl; }
    }
}
