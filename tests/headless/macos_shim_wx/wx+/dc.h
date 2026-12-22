#pragma once
#include <wx/gdicmn.h>
namespace zen
{
inline int dipToWxsize(int d) { return d; }
inline int dipToScreen(int d) { return d; }
inline int getDpiScalePercent() { return 100; }
}
