//CSV export: compiles the REAL "fmtValue" of MainDialog::onMenuExportFileList(), which regression_test.py cuts out of ui/main_dlg.cpp
//    csv_test <separator> <value>...   writes one CSV row to STDOUT
#include <iostream>
#include <zen/utf.h>
#include <zen/string_tools.h>
using namespace zen;

int main(int argc, char* argv[])
{
    const char CSV_SEP = argv[1][0];
#include "csv_extract.inc"
    for (int i = 2; i < argc; ++i)
        std::cout << (i > 2 ? std::string(1, CSV_SEP) : std::string()) << fmtValue(utfTo<std::wstring>(std::string(argv[i])));
    std::cout << "\n";
}
