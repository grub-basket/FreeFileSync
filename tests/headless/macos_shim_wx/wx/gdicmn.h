#pragma once
#include "language.h"
struct wxPoint { int x = 0; int y = 0; bool operator==(const wxPoint&) const = default; };
struct wxSize  { int x = 0; int y = 0; bool operator==(const wxSize &) const = default; };
constexpr unsigned char wxALPHA_OPAQUE = 0xff;
class wxColor
{
public:
    void Set(unsigned char r, unsigned char g, unsigned char b) { r_ = r; g_ = g; b_ = b; ok_ = true; }
    bool IsOk() const { return ok_; }
    unsigned char Red() const { return r_; }
    unsigned char Green() const { return g_; }
    unsigned char Blue() const { return b_; }
    unsigned char Alpha() const { return wxALPHA_OPAQUE; }
    bool operator==(const wxColor&) const = default;
private:
    unsigned char r_ = 0, g_ = 0, b_ = 0; bool ok_ = false;
};
