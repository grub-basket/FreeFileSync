/*  Test driver for config.cpp + base_tools.cpp (configuration files, merging, global settings), built by build_config.sh.
    Includes config.cpp and the headless engine driver directly, so real config files are parsed, migrated, merged and then compared/synced.

    config_driver sync <0|1> <file.ffs_gui|ffs_batch> [more config files]     readAnyConfig() + compare(), prints the plan; 1: also synchronize
    config_driver batch <0|1> <file.ffs_batch>                                same via readBatchConfig(); a warning aborts, as in application.cpp
    config_driver save <target.ffs_gui> <file> [more config files]            readAnyConfig() + writeConfig(): "Save as" of a (merged) configuration
    config_driver global-session <GlobalSettings.xml>                         start + end of an FFS session that changes nothing
    config_driver global-overlap <GlobalSettings.xml> gui|<own cfg> [other:|own:]<action> ...
                                                                              A GUI or the batch job <own cfg> loads the settings; then every action in the given order:
                                                                              "other:" = a different instance loads, changes and saves, "own:" = change by this instance;
                                                                              finally this instance saves.
        actions: run=<cfg>@<time>  insync=<cfg>@<time>  add=<cfg>  remove=<cfg>  verify  nowarn  progress=<width>
        other:broken-batch   the settings file gets broken, then a batch job starts and ends: it replaces the file by default settings
    The global-* commands use the load/save functions called by application.cpp and main_dlg.cpp, which need wxWidgets and can't be built here.
    FFS_TEST_READ_ERRORS=<n>: the first n times that a configuration file is loaded fail with a (temporary) read error   */
#define main ffs_headless_main
#include "ffs_headless.cpp"
#undef main
#include <zenxml/xml.h>

namespace zen
{
XmlDoc loadXmlTest(const Zstring& filePath) //throw FileError
{
    static int errorsLeft = [] { const char* v = ::getenv("FFS_TEST_READ_ERRORS"); return v ? std::atoi(v) : 0; }();
    if (errorsLeft > 0)
    {
        --errorsLeft;
        std::cout << "READ-ERROR" << std::endl;
        throw FileError(L"temporary read error");
    }
    return loadXml(filePath); //throw FileError
}
}
#define loadXml loadXmlTest
#include <FreeFileSync/Source/config.cpp>
#undef loadXml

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

GlobalConfig loadGlobal(Zstring& path) //see Application::onEnterEventLoop()
{
    std::wstring errorMsg;
    const GlobalConfig globalCfg = loadGlobalConfig(path, errorMsg);
    if (!errorMsg.empty()) std::cout << "LOAD-ERROR " << u8(errorMsg) << std::endl;
    if (path.empty())      std::cout << "NOT-SAVING" << std::endl;
    return globalCfg;
}

void changeGlobal(GlobalConfig& cfg, const std::string& action)
{
    const std::string name = action.substr(0, action.find('='));
    const std::string arg  = action.find('=') == std::string::npos ? "" : action.substr(action.find('=') + 1);
    const Zstring cfgPath  = utfTo<Zstring>(arg.substr(0, arg.find('@')));
    const time_t  runTime  = arg.find('@') == std::string::npos ? 0 : std::stoll(arg.substr(arg.find('@') + 1));

    std::vector<ConfigFileItem>& history = cfg.mainDlg.config.fileHistory;

    if (name == "run" || name == "insync")
    {
        for (ConfigFileItem& cfi : history)
            if (equalNativePath(cfi.cfgFilePath, cfgPath))
            {
                cfi.lastRunStats.startTime = runTime;
                if (name == "run") //"insync": see ConfigView::setLastInSyncTime()
                {
                    cfi.lastRunStats.syncResult = TaskResult::error;
                    cfi.lastRunStats.itemsProcessed = static_cast<int>(runTime);
                }
            }
    }
    else if (name == "add")      history.emplace_back(cfgPath, LastRunStats(), wxColor());
    else if (name == "remove")   std::erase_if(history, [&](const ConfigFileItem& cfi) { return equalNativePath(cfi.cfgFilePath, cfgPath); });
    else if (name == "verify")   cfg.verifyFileCopy = true;
    else if (name == "nowarn")   cfg.warnDlgs.warnFolderNotExisting = false;
    else if (name == "progress") cfg.dpiLayouts[getDpiScalePercent()].progressDlg.size.x = std::stoi(arg);
    else throw FileError(L"unknown action: " + utfTo<std::wstring>(action));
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
            Zstring path = utfTo<Zstring>(a[1]);
            const GlobalConfig cfg = loadGlobal(path);
            saveGlobalConfigGui(cfg, cfg.mainDlg.config.fileHistory, path); //throw FileError
            return 0;
        }
        if (a.size() >= 3 && a[0] == "global-overlap")
        {
            Zstring path = utfTo<Zstring>(a[1]);
            const GlobalConfig onLoad = loadGlobal(path);
            GlobalConfig own = onLoad;
            for (size_t i = 3; i < a.size(); ++i)
                if (startsWith(a[i], "own:"))
                    changeGlobal(own, a[i].substr(4)); //throw FileError
                else if (a[i] == "other:broken-batch")
                {
                    Zstring otherPath = utfTo<Zstring>(a[1]);
                    setFileContent(otherPath, "<?xml broken", nullptr); //throw FileError
                    GlobalConfig other = loadGlobal(otherPath);
                    saveGlobalConfigBatch(other, GlobalConfig(other), Zstr("/jobs/batch.ffs_batch"), otherPath); //throw FileError
                }
                else if (startsWith(a[i], "other:"))
                {
                    GlobalConfig other = readGlobalConfig(utfTo<Zstring>(a[1])).first; //throw FileError
                    changeGlobal(other, a[i].substr(6)); //throw FileError
                    writeConfig(other, utfTo<Zstring>(a[1])); //throw FileError
                }
                else throw FileError(L"own: or other: expected");

            if (a[2] == "gui")
                saveGlobalConfigGui(own, onLoad.mainDlg.config.fileHistory, path); //throw FileError
            else
                saveGlobalConfigBatch(own, onLoad, utfTo<Zstring>(a[2]), path); //throw FileError
            return 0;
        }
        std::cerr << "bad arguments, see config_driver.cpp\n";
        return 3;
    }
    catch (const FileError& e) { std::cout << "FILE-ERROR " << u8(e.toString()) << std::endl; return 3; }
}
