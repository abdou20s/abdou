#include <windows.h>
#include <shlwapi.h>
#include <strsafe.h>
#include <objbase.h>
#include <new>

#include "ClassFactory.h"
#include <initguid.h>
#include "guid.h"

#pragma comment(lib, "shlwapi.lib")

HMODULE g_hModule = nullptr;
LONG g_cRef = 0;

BOOL APIENTRY DllMain(HMODULE hModule, DWORD reason, LPVOID)
{
    if (reason == DLL_PROCESS_ATTACH) {
        g_hModule = hModule;
        DisableThreadLibraryCalls(hModule);
    }
    return TRUE;
}

STDAPI DllGetClassObject(REFCLSID rclsid, REFIID riid, void** ppv)
{
    if (!ppv) return E_POINTER;
    *ppv = nullptr;
    if (rclsid != CLSID_FaceLockCP) return CLASS_E_CLASSNOTAVAILABLE;

    auto* factory = new (std::nothrow) FaceLockClassFactory();
    if (!factory) return E_OUTOFMEMORY;

    HRESULT hr = factory->QueryInterface(riid, ppv);
    factory->Release();
    return hr;
}

STDAPI DllCanUnloadNow()
{
    return (g_cRef == 0) ? S_OK : S_FALSE;
}

static HRESULT SetRegKeyString(HKEY hRoot, PCWSTR subKey, PCWSTR valueName, PCWSTR value)
{
    HKEY key = nullptr;
    LONG lr = RegCreateKeyExW(
        hRoot,
        subKey,
        0,
        nullptr,
        REG_OPTION_NON_VOLATILE,
        KEY_WRITE,
        nullptr,
        &key,
        nullptr);
    if (lr != ERROR_SUCCESS) return HRESULT_FROM_WIN32(lr);

    lr = RegSetValueExW(
        key,
        valueName,
        0,
        REG_SZ,
        reinterpret_cast<const BYTE*>(value),
        static_cast<DWORD>((wcslen(value) + 1) * sizeof(WCHAR)));
    RegCloseKey(key);
    return HRESULT_FROM_WIN32(lr);
}

STDAPI DllRegisterServer()
{
    WCHAR dllPath[MAX_PATH] = {};
    if (!GetModuleFileNameW(g_hModule, dllPath, ARRAYSIZE(dllPath))) {
        return HRESULT_FROM_WIN32(GetLastError());
    }

    WCHAR guidText[64] = {};
    StringFromGUID2(CLSID_FaceLockCP, guidText, ARRAYSIZE(guidText));

    WCHAR clsidKey[128] = {};
    StringCchPrintfW(clsidKey, ARRAYSIZE(clsidKey), L"CLSID\\%s", guidText);
    HRESULT hr = SetRegKeyString(
        HKEY_CLASSES_ROOT,
        clsidKey,
        nullptr,
        L"FaceLock Credential Provider Prototype");
    if (FAILED(hr)) return hr;

    WCHAR inprocKey[256] = {};
    StringCchPrintfW(inprocKey, ARRAYSIZE(inprocKey), L"CLSID\\%s\\InProcServer32", guidText);
    hr = SetRegKeyString(HKEY_CLASSES_ROOT, inprocKey, nullptr, dllPath);
    if (FAILED(hr)) return hr;
    hr = SetRegKeyString(HKEY_CLASSES_ROOT, inprocKey, L"ThreadingModel", L"Apartment");
    if (FAILED(hr)) return hr;

    WCHAR cpKey[256] = {};
    StringCchPrintfW(
        cpKey,
        ARRAYSIZE(cpKey),
        L"SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Authentication\\Credential Providers\\%s",
        guidText);
    hr = SetRegKeyString(HKEY_LOCAL_MACHINE, cpKey, nullptr, L"FaceLock");
    if (FAILED(hr)) return hr;

    // Keep the NT path too for compatibility with older FaceLock installs.
    WCHAR cpNtKey[256] = {};
    StringCchPrintfW(
        cpNtKey,
        ARRAYSIZE(cpNtKey),
        L"SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\Authentication\\Credential Providers\\%s",
        guidText);

    return SetRegKeyString(HKEY_LOCAL_MACHINE, cpNtKey, nullptr, L"FaceLock");
}

STDAPI DllUnregisterServer()
{
    WCHAR guidText[64] = {};
    StringFromGUID2(CLSID_FaceLockCP, guidText, ARRAYSIZE(guidText));

    WCHAR clsidKey[128] = {};
    StringCchPrintfW(clsidKey, ARRAYSIZE(clsidKey), L"CLSID\\%s", guidText);
    SHDeleteKeyW(HKEY_CLASSES_ROOT, clsidKey);

    WCHAR cpKey[256] = {};
    StringCchPrintfW(
        cpKey,
        ARRAYSIZE(cpKey),
        L"SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Authentication\\Credential Providers\\%s",
        guidText);
    SHDeleteKeyW(HKEY_LOCAL_MACHINE, cpKey);

    WCHAR cpNtKey[256] = {};
    StringCchPrintfW(
        cpNtKey,
        ARRAYSIZE(cpNtKey),
        L"SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\Authentication\\Credential Providers\\%s",
        guidText);
    SHDeleteKeyW(HKEY_LOCAL_MACHINE, cpNtKey);

    return S_OK;
}
