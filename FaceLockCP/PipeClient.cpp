#include "PipeClient.h"

#include <cstring>

bool PipeClient::CheckFace()
{
    if (!WaitNamedPipeW(PIPE_PATH, PIPE_TIMEOUT_MS)) {
        return false;
    }

    HANDLE hPipe = CreateFileW(
        PIPE_PATH,
        GENERIC_READ | GENERIC_WRITE,
        0,
        nullptr,
        OPEN_EXISTING,
        0,
        nullptr);

    if (hPipe == INVALID_HANDLE_VALUE) {
        return false;
    }

    static const char request[] = "CHECK_FACE";
    DWORD written = 0;
    BOOL ok = WriteFile(
        hPipe,
        request,
        static_cast<DWORD>(std::strlen(request)),
        &written,
        nullptr);

    if (!ok || written == 0) {
        CloseHandle(hPipe);
        return false;
    }

    char buffer[BUFSIZE] = {};
    DWORD read = 0;
    ok = ReadFile(hPipe, buffer, BUFSIZE - 1, &read, nullptr);
    CloseHandle(hPipe);

    if (!ok || read == 0) {
        return false;
    }

    buffer[read] = '\0';
    return std::strcmp(buffer, "MATCH_SUCCESS") == 0;
}
