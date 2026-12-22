/*  Test library for file names with broken UTF-8, which macOS file systems refuse to store.
    On disk the name contains "%E9"; the program that this library is inserted into sees and uses the byte 0xE9.
      clang -dynamiclib -o <out>/latin1_names.dylib latin1_names.c      then   DYLD_INSERT_LIBRARIES=<out>/latin1_names.dylib ffs_headless ... */
#include <dirent.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdio.h>
#include <string.h>
#include <sys/attr.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <unistd.h>

static int hexVal(char c) { return c >= '0' && c <= '9' ? c - '0' : c >= 'A' && c <= 'F' ? c - 'A' + 10 : -1; }

/* engine name -> disk name (the tests use no valid non-ASCII names) */
static const char* toDisk(const char* s, char* buf)
{
    char* o = buf;
    for (; *s; ++s)
        if ((unsigned char)*s >= 0x80) o += sprintf(o, "%%%02X", (unsigned char)*s);
        else *o++ = *s;
    *o = 0;
    return buf;
}

static void fromDisk(char* s)
{
    char* o = s;
    while (*s)
        if (s[0] == '%' && hexVal(s[1]) >= 8 && hexVal(s[2]) >= 0) { *o++ = (char)(hexVal(s[1]) * 16 + hexVal(s[2])); s += 3; }
        else *o++ = *s++;
    *o = 0;
}

static struct dirent* my_readdir(DIR* d)
{
    struct dirent* e = readdir(d);
    if (e) { fromDisk(e->d_name); e->d_namlen = strlen(e->d_name); }
    return e;
}
static int my_open(const char* p, int fl, ...)
{
    char b[8192]; va_list a; va_start(a, fl);
    const int m = fl & O_CREAT ? va_arg(a, int) : 0; va_end(a);
    return open(toDisk(p, b), fl, m);
}
static int my_lstat    (const char* p, struct stat* s)                                    { char b[8192]; return lstat(toDisk(p, b), s); }
static int my_stat     (const char* p, struct stat* s)                                    { char b[8192]; return stat(toDisk(p, b), s); }
static int my_unlink   (const char* p)                                                    { char b[8192]; return unlink(toDisk(p, b)); }
static DIR* my_opendir (const char* p)                                                    { char b[8192]; return opendir(toDisk(p, b)); }
static int my_mkdir    (const char* p, mode_t m)                                          { char b[8192]; return mkdir(toDisk(p, b), m); }
static int my_utimes   (const char* p, const struct timeval t[2])                         { char b[8192]; return utimes(toDisk(p, b), t); }
static int my_utimensat(int fd, const char* p, const struct timespec t[2], int fl)        { char b[8192]; return utimensat(fd, toDisk(p, b), t, fl); }
static int my_setattrlist(const char* p, void* l, void* v, size_t n, unsigned int o)      { char b[8192]; return setattrlist(toDisk(p, b), l, v, n, o); }
static int my_rename   (const char* f, const char* t)                                     { char b[8192], c[8192]; return rename(toDisk(f, b), toDisk(t, c)); }

#define INTERPOSE(o) __attribute__((used)) static struct { const void* n_; const void* o_; } i_##o __attribute__((section("__DATA,__interpose"))) = { (const void*)my_##o, (const void*)o };
INTERPOSE(readdir)
INTERPOSE(open)
INTERPOSE(opendir)
INTERPOSE(mkdir)
INTERPOSE(lstat)
INTERPOSE(stat)
INTERPOSE(unlink)
INTERPOSE(utimes)
INTERPOSE(utimensat)
INTERPOSE(setattrlist)
INTERPOSE(rename)
