//formatTime() of UTC and local times, zen/time.h; run with different TZ environment variables
//    format_time_test               every hour 1980-2037: output must be the components that were passed in, with correct weekday + day of year
//    format_time_test <utc time_t>  the strings that are sent to an FTP server (MFMT) and to Google Drive
#include <iostream>
#include <string>
#include <zen/time.h>
#include <zen/utf.h>

using namespace zen;

int main(int argc, char* argv[])
{
    if (argc > 1)
    {
        const time_t t = std::stoll(argv[1]);
        std::cout << utfTo<std::string>(formatTime(Zstr("%Y%m%d%H%M%S"), getUtcTime(t))) << ' ' << utfTo<std::string>(formatTime(Zstr("%Y-%m-%dT%H:%M:%S.000Z"), getUtcTime(t))) << std::endl;
        return 0;
    }
    int badUtc = 0, badLocal = 0; std::string first;
    for (time_t t = 315532800; t < 2145916800; t += 1800)
    {
        char buf[100] = {}; std::tm tmp = {};
        ::gmtime_r(&t, &tmp); std::strftime(buf, sizeof(buf), "%Y-%m-%d %H:%M:%S %w %j", &tmp);
        if (utfTo<std::string>(formatTime(Zstr("%Y-%m-%d %H:%M:%S %w %j"), getUtcTime(t))) != buf) { ++badUtc; if (first.empty()) first = buf; }

        //%z: in the repeated hour after DST the offset is ambiguous => compare local time without it
        ::localtime_r(&t, &tmp); std::strftime(buf, sizeof(buf), "%Y-%m-%d %H:%M:%S %w %j", &tmp);
        if (utfTo<std::string>(formatTime(Zstr("%Y-%m-%d %H:%M:%S %w %j"), getLocalTime(t))) != buf) ++badLocal;
        const time_t noon = t - t % 86400 + 43200;
        if (t % 86400 == 0)
        {
            ::localtime_r(&noon, &tmp); std::strftime(buf, sizeof(buf), "%z", &tmp);
            if (utfTo<std::string>(formatTime(Zstr("%z"), getLocalTime(noon))) != buf) ++badLocal;
        }
    }
    std::cout << "badUtc=" << badUtc << " badLocal=" << badLocal << (first.empty() ? "" : " first: " + first) << std::endl;
    return badUtc || badLocal;
}
