/*  Test driver for config.cpp + base_tools.cpp (configuration files, merging, global settings), built by build_config.sh.
    Includes config.cpp and the headless engine driver directly, so real config files are parsed, migrated, merged and then compared/synced.

    config_driver sync <0|1> <file.ffs_gui|ffs_batch> [more config files]     readAnyConfig() + compare(), prints the plan; 1: also synchronize
    config_driver batch <0|1> <file.ffs_batch>                                same via readBatchConfig(); a warning aborts, as in application.cpp
    config_driver save <target.ffs_gui> <file> [more config files]            readAnyConfig() + writeConfig(): "Save as" of a (merged) configuration
    config_driver global-session <GlobalSettings.xml>                         start + end of an FFS session: the calls of application.cpp:417-436 and :745
    config_driver global-overlap <GlobalSettings.xml> <own cfg> <other cfg>   batch job <own cfg> runs while another instance changes an option
                                                                              and finishes <other cfg>: the calls of application.cpp:421, :672-690 and :745
    The global-* commands REPEAT the calls made by application.cpp, which needs wxWidgets and can't be built here.                   */
#define main ffs_headless_main
#include "ffs_headless.cpp"
#undef main
#include <FreeFileSync/Source/config.cpp>

Zstring fff::getResourceDirPath() { return Zstr("/ffs-test-resources"); }
Zstring fff::getConfigDirPath  () { const char* v = ::getenv("FFS_TEST_ROOT"); return v ? v : "/nonexistent"; }
Zstring fff::getInstallDirPath () { return Zstr("/ffs-test-install"); }
wxLanguage fff::getDefaultLanguage() { return wxLANGUAGE_ENGLISH_US; }

namespace
{
int runMainCfg(const MainConfiguration& mainCfg, bool doSync)
{
    Callback cb; WarningDialogs warnings; std::unique_ptr<LockHolder> locks;
    FolderComparison folderCmp = compare(warnings, 2, nullptr, false, true, locks, extractCompareCfg(mainCfg), cb);
    int n = 0;
    for (auto& base : asRange(folderCmp)) { std::cout << "PAIR    " << ++n << std::endl; printPlan(base); }
    if (doSync && !folderCmp.empty())
        synchronize(std::chrono::system_clock::now(), false, false, false, true, false, extractSyncCfg(mainCfg), folderCmp, warnings, cb);
    return cb.errors ? 1 : 0;
}

GlobalConfig loadGlobal(const Zstring& path) //application.cpp:417-436
{
    GlobalConfig globalCfg;
    try
    {
        std::wstring warningMsg;
        std::tie(globalCfg, warningMsg) = readGlobalConfig(path); //throw FileError
        if (!warningMsg.empty()) std::cout << "IGNORED-WARNING " << u8(warningMsg) << std::endl; //only an assert() in application.cpp
    }
    catch (const FileError& e) { std::cout << "LOAD-ERROR " << u8(e.toString()) << std::endl; }
    return globalCfg;
}

void setLastRun(GlobalConfig& cfg, const Zstring& cfgPath, time_t startTime) //application.cpp:672-690
{
    for (ConfigFileItem& cfi : cfg.mainDlg.config.fileHistory)
        if (equalNativePath(cfi.cfgFilePath, cfgPath))
        {
            cfi.lastRunStats.startTime  = startTime;
            cfi.lastRunStats.syncResult = TaskResult::error;
            break;
        }
}
}

int main(int argc, char* argv[])
{
    const std::vector<std::string> a(argv + 1, argv + argc);
    try
    {
        auto files = [&](size_t from) { std::vector<Zstring> v; for (size_t i = from; i < a.size(); ++i) v.push_back(utfTo<Zstring>(a[i])); return v; };

        if (a.size() >= 3 && (a[0] == "sync" || a[0] == "save"))
        {
            const auto& [guiCfg, warningMsg] = readAnyConfig(files(2)); //throw FileError
            if (!warningMsg.empty()) std::cout << "CFG-WARNING " << u8(warningMsg) << std::endl;
            if (a[0] == "sync")
                return runMainCfg(guiCfg.mainCfg, a[1] == "1");
            writeConfig(guiCfg, utfTo<Zstring>(a[1])); //throw FileError
            return 0;
        }
        if (a.size() == 3 && a[0] == "batch")
        {
            const auto& [batchCfg, warningMsg] = readBatchConfig(utfTo<Zstring>(a[2])); //throw FileError
            if (!warningMsg.empty()) throw FileError(warningMsg); //application.cpp:470
            return runMainCfg(batchCfg.guiCfg.mainCfg, a[1] == "1");
        }
        if (a.size() == 2 && a[0] == "global-session")
        {
            const GlobalConfig cfg = loadGlobal(utfTo<Zstring>(a[1]));
            writeConfig(cfg, utfTo<Zstring>(a[1])); //application.cpp:745; the GUI writes its own complete copy the same way (main_dlg.cpp:1166)
            return 0;
        }
        if (a.size() == 4 && a[0] == "global-overlap")
        {
            const Zstring path = utfTo<Zstring>(a[1]);
            GlobalConfig batchA = loadGlobal(path); //batch A starts...
            {
                GlobalConfig other = loadGlobal(path); //...meanwhile: another instance
                other.verifyFileCopy = true;
                setLastRun(other, utfTo<Zstring>(a[3]), 2000);
                writeConfig(other, path);
            }
            setLastRun(batchA, utfTo<Zstring>(a[2]), 1500);
            writeConfig(batchA, path); //batch A ends
            return 0;
        }
        std::cerr << "bad arguments, see config_driver.cpp\n";
        return 3;
    }
    catch (const FileError& e) { std::cout << "FILE-ERROR " << u8(e.toString()) << std::endl; return 3; }
}
