#pragma once
//Minimal stand-ins for the few wxWidgets value types used by config.h/config.cpp. Test builds only.
#include <string>
enum wxLanguage
{
    wxLANGUAGE_UNKNOWN,
    wxLANGUAGE_ENGLISH_US,
    wxLANGUAGE_ENGLISH_UK,
    wxLANGUAGE_CHINESE_CHINA,
    wxLANGUAGE_CHINESE_TAIWAN,
    wxLANGUAGE_NORWEGIAN,
    wxLANGUAGE_PORTUGUESE_BRAZILIAN,
    wxLANGUAGE_GERMAN,
};

class wxString : public std::wstring
{
public:
    using std::wstring::wstring;
    wxString() {}
    wxString(const std::wstring& s) : std::wstring(s) {}
};

struct wxLanguageInfo { int Language = wxLANGUAGE_UNKNOWN; };
