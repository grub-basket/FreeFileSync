/*  "Synchronize selection" without a GUI: compiles the REAL source of MainDialog::startSyncForSelecction().
    regression_test.py cuts that part out of ui/main_dlg.cpp into "partial_sync_extract.inc"; everything GUI-related is a stub here.

    partial_sync_test <left> <right> <folder to select> <child to exclude> <shell command run after the comparison> [grid]
      "grid": keep a weak_ptr to every item like ui/file_view.cpp does (keeps the raw memory of destroyed items allocated)
    Build with -fsanitize=address: writing to a destroyed item is then reported unless "grid" is given.             */
#include <iostream>
#include <unordered_set>
#include <zen/globals.h>
#include <zen/error_log.h>
#include <FreeFileSync/Source/base/comparison.h>
#include <FreeFileSync/Source/base/synchronization.h>
#include <FreeFileSync/Source/base/algorithm.h>

using namespace zen;

namespace fff
{
struct Log : public ProcessCallback
{
    void out(const char* kind, const std::wstring& msg) { std::cout << kind << utfTo<std::string>(msg) << std::endl; }
    void updateDataProcessed(int, int64_t) override {}
    void updateDataTotal    (int, int64_t) override {}
    void requestUiUpdate(bool) override {}
    void updateStatus(std::wstring&&) override {}
    void logMessage(const std::wstring& msg, MsgType) override { out("LOG     ", msg); }
    void reportWarning(const std::wstring& msg, bool&) override { out("WARNING ", msg); }
    Response reportError(const ErrorInfo& e) override { out("ERROR   ", e.msg); return ignore; }
    void reportFatalError(const std::wstring& msg) override { out("FATAL   ", msg); }
    void initNewPhase(int, int64_t, ProcessPhase) override {}
};

struct CancelProcess {};
enum class ConfirmationButton { accept, cancel };
struct StubGrid { void Refresh() {} };
struct StubView { void removeInvalidRows() {} };
namespace filegrid { void refresh(StubGrid&, StubGrid&, StubGrid&) {} StubView& getDataView(StubGrid&) { static StubView v; return v; } }
struct FocusPreserver { ~FocusPreserver() {} };
struct StubSummary { std::chrono::milliseconds totalTime{}; };
struct StubFullLog { ErrorLog log; std::chrono::milliseconds totalTime{}; };
struct StubGlobalCfg
{
    struct { bool confirmSyncStart = false; } confirmDlgs;
    WarningDialogs warnDlgs; Zstring soundFileAlertPending;
    bool verifyFileCopy = false, copyLockedFiles = false, copyFilePermissions = false, failSafeFileCopy = true, runWithBackgroundPriority = false;
};
struct StubGuiCfg { MainConfiguration mainCfg; };
void append(ErrorLog&, const ErrorLog&) {}

class MainDialog
{
public:
    void startSyncForSelecction(const std::vector<FileSystemObject*>& selection);

    void setLastOperationLog(const StubSummary&, const std::shared_ptr<const ErrorLog>&) {}
    void updateGui() {}
    const StubGuiCfg& getConfig() const { return cfg; }

    StubGrid g; StubGrid *m_gridMainL = &g, *m_gridMainC = &g, *m_gridMainR = &g, *m_gridOverview = &g;
    bool operationInProgress_ = false;
    FolderComparison folderCmp_; StubGlobalCfg globalCfg_; StubGuiCfg cfg;
    std::unique_ptr<StubFullLog> fullSyncLog_ = std::make_unique<StubFullLog>();
};
struct UiInputDisabler { UiInputDisabler(MainDialog&, bool) {} };
struct StatusHandlerTemporaryPanel : public Log
{
    struct Result { StubSummary summary; SharedRef<const ErrorLog> errorLog; };
    template <class... Args> explicit StatusHandlerTemporaryPanel(Args&&...) {}
    Result prepareResult() { return {{}, makeSharedRef<const ErrorLog>()}; }
};
template <class... Args> ConfirmationButton showSyncConfirmationDlg(Args&&...) { return ConfirmationButton::accept; }
void logNonDefaultSettings(const StubGlobalCfg&, PhaseCallback&) {}
}

using namespace fff;

#include "partial_sync_extract.inc"

namespace
{
template <class F> void forAll(ContainerObject& con, F f)
{
    for (FilePair& o    : con.files     ()) f(o);
    for (SymlinkPair& o : con.symlinks  ()) f(o);
    for (FolderPair& o  : con.subfolders()) { f(o); forAll(o, f); }
}
}

int main(int argc, char* argv[])
{
    if (argc < 6) return 3;
    MainDialog dlg; Log log; WarningDialogs warnings; std::unique_ptr<LockHolder> locks;
    dlg.cfg.mainCfg.firstPair.folderPathPhraseLeft  = utfTo<Zstring>(std::string(argv[1]));
    dlg.cfg.mainCfg.firstPair.folderPathPhraseRight = utfTo<Zstring>(std::string(argv[2]));
    dlg.cfg.mainCfg.syncCfg.directionCfg = getDefaultSyncCfg(SyncVariant::mirror);
    dlg.folderCmp_ = compare(warnings, 2, nullptr, false, false, locks, extractCompareCfg(dlg.cfg.mainCfg), log);

    std::vector<FileSystemObject*> selection; std::vector<std::weak_ptr<FileSystemObject>> gridRefs; std::weak_ptr<FileSystemObject> excluded;
    forAll(dlg.folderCmp_.at(0).ref(), [&](FileSystemObject& o)
    {
        const std::string rel = utfTo<std::string>(o.getRelativePath<SelectSide::left>());
        if (rel == argv[3]) selection.push_back(&o);
        if (rel == argv[4]) { o.setActive(false); excluded = o.weak_from_this(); }
        if (argc > 6) gridRefs.push_back(o.weak_from_this());
    });
    if (selection.empty() || excluded.expired()) { std::cout << "SETUP item not found" << std::endl; return 3; }
    if (argc <= 6) excluded.reset(); //don't keep the memory alive

    if (std::system(argv[5]) != 0) return 3;
    dlg.startSyncForSelecction(selection);

    int inactive = 0, items = 0;
    forAll(dlg.folderCmp_.at(0).ref(), [&](FileSystemObject& o) { ++items; if (!o.isActive()) ++inactive; });
    std::cout << "DONE items=" << items << " inactive=" << inactive << (argc > 6 ? excluded.expired() ? " excluded item destroyed" : " excluded item alive" : "") << std::endl;
}
