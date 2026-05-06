#pragma once

#include <windows.h>

class PipeClient
{
public:
    // Returns true only when the Python service replies MATCH_SUCCESS.
    static bool CheckFace();

private:
    static constexpr WCHAR PIPE_PATH[] = L"\\\\.\\pipe\\PKFacelockPipe";
    static constexpr DWORD PIPE_TIMEOUT_MS = 8000;
    static constexpr DWORD BUFSIZE = 64;
};
