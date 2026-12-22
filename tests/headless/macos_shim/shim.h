//Force-included when building the (Linux-only) engine sources on macOS for headless tests. NOT for production use.
#pragma once
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/random.h> //getentropy
#include <fcntl.h>
#include <unistd.h>

#define st_atim st_atimespec
#define st_mtim st_mtimespec
#define st_ctim st_ctimespec

#ifndef __GLIBC_PREREQ
    #define __GLIBC_PREREQ(maj, min) 1
#endif

#define POSIX_FADV_SEQUENTIAL 2
#define POSIX_FADV_DONTNEED   4
static inline int posix_fadvise(int, off_t, off_t, int) { return 0; }

#include <crt_externs.h>
#define environ (*_NSGetEnviron())
#include <langinfo.h>
#define _NL_TIME_FIRST_WEEKDAY CODESET //value is not used by the tests

#define LIBSSH2_ERROR_STORE_OVERFLOW (-1001) //only in the libssh2 version patched by FreeFileSync
