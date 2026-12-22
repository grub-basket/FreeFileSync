#pragma once
#include "language.h"
struct wxUILocale
{
    static wxString GetLanguageCanonicalName(int lng) { return lng == wxLANGUAGE_GERMAN ? L"de_DE" : lng == wxLANGUAGE_ENGLISH_UK ? L"en_GB" : L"en_US"; }
    static const wxLanguageInfo* FindLanguageInfo(const wxString& name)
    {
        static const wxLanguageInfo de{wxLANGUAGE_GERMAN}, uk{wxLANGUAGE_ENGLISH_UK}, us{wxLANGUAGE_ENGLISH_US};
        return name == L"de_DE" ? &de : name == L"en_GB" ? &uk : name == L"en_US" ? &us : nullptr;
    }
};
