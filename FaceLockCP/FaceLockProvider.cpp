#include "FaceLockProvider.h"

#include <new>
#include <shlwapi.h>
#include <strsafe.h>

#include "PipeClient.h"

#pragma comment(lib, "shlwapi.lib")

extern LONG g_cRef;

enum FIELD_ID : DWORD
{
    FI_LABEL = 0,
    FI_SUBMIT = 1,
    FI_COUNT = 2,
};

static const CREDENTIAL_PROVIDER_FIELD_DESCRIPTOR g_rgFieldDescriptors[FI_COUNT] =
{
    { FI_LABEL, CPFT_LARGE_TEXT, const_cast<PWSTR>(L"FaceLock"), GUID_NULL },
    { FI_SUBMIT, CPFT_SUBMIT_BUTTON, const_cast<PWSTR>(L"Check face"), GUID_NULL },
};

static const struct
{
    CREDENTIAL_PROVIDER_FIELD_STATE state;
    CREDENTIAL_PROVIDER_FIELD_INTERACTIVE_STATE istate;
} g_rgFieldStates[FI_COUNT] =
{
    { CPFS_DISPLAY_IN_SELECTED_TILE, CPFIS_NONE },
    { CPFS_DISPLAY_IN_SELECTED_TILE, CPFIS_FOCUSED },
};

FaceLockCredential::FaceLockCredential()
    : m_cRef(1),
      m_pCredProvCredentialEvents(nullptr),
      m_pCredProvUser(nullptr)
{
    InterlockedIncrement(&g_cRef);
}

FaceLockCredential::~FaceLockCredential()
{
    if (m_pCredProvCredentialEvents) m_pCredProvCredentialEvents->Release();
    if (m_pCredProvUser) m_pCredProvUser->Release();
    InterlockedDecrement(&g_cRef);
}

IFACEMETHODIMP FaceLockCredential::QueryInterface(REFIID riid, void** ppv)
{
    if (!ppv) return E_POINTER;
    *ppv = nullptr;

    if (riid == IID_IUnknown || riid == IID_ICredentialProviderCredential) {
        *ppv = static_cast<ICredentialProviderCredential*>(this);
        AddRef();
        return S_OK;
    }
    return E_NOINTERFACE;
}

IFACEMETHODIMP_(ULONG) FaceLockCredential::AddRef()
{
    return InterlockedIncrement(&m_cRef);
}

IFACEMETHODIMP_(ULONG) FaceLockCredential::Release()
{
    LONG c = InterlockedDecrement(&m_cRef);
    if (c == 0) delete this;
    return c;
}

HRESULT FaceLockCredential::Initialize(ICredentialProviderUser* pcpUser)
{
    if (!pcpUser) return S_OK;
    m_pCredProvUser = pcpUser;
    m_pCredProvUser->AddRef();
    return S_OK;
}

IFACEMETHODIMP FaceLockCredential::Advise(ICredentialProviderCredentialEvents* pcpce)
{
    if (m_pCredProvCredentialEvents) m_pCredProvCredentialEvents->Release();
    m_pCredProvCredentialEvents = pcpce;
    if (m_pCredProvCredentialEvents) m_pCredProvCredentialEvents->AddRef();
    return S_OK;
}

IFACEMETHODIMP FaceLockCredential::UnAdvise()
{
    if (m_pCredProvCredentialEvents) {
        m_pCredProvCredentialEvents->Release();
        m_pCredProvCredentialEvents = nullptr;
    }
    return S_OK;
}

IFACEMETHODIMP FaceLockCredential::SetSelected(BOOL* pbAutoLogon)
{
    if (!pbAutoLogon) return E_POINTER;
    *pbAutoLogon = FALSE;
    return S_OK;
}

IFACEMETHODIMP FaceLockCredential::SetDeselected()
{
    return S_OK;
}

IFACEMETHODIMP FaceLockCredential::GetFieldState(
    DWORD dwFieldID,
    CREDENTIAL_PROVIDER_FIELD_STATE* pcpfs,
    CREDENTIAL_PROVIDER_FIELD_INTERACTIVE_STATE* pcpfis)
{
    if (!pcpfs || !pcpfis) return E_POINTER;
    if (dwFieldID >= FI_COUNT) return E_INVALIDARG;

    *pcpfs = g_rgFieldStates[dwFieldID].state;
    *pcpfis = g_rgFieldStates[dwFieldID].istate;
    return S_OK;
}

IFACEMETHODIMP FaceLockCredential::GetStringValue(DWORD dwFieldID, PWSTR* ppwsz)
{
    if (!ppwsz) return E_POINTER;
    *ppwsz = nullptr;

    if (dwFieldID == FI_LABEL) {
        return SHStrDupW(L"Look at the camera, then press Check face.", ppwsz);
    }
    return E_INVALIDARG;
}

IFACEMETHODIMP FaceLockCredential::GetBitmapValue(DWORD, HBITMAP*) { return E_NOTIMPL; }
IFACEMETHODIMP FaceLockCredential::GetCheckboxValue(DWORD, BOOL*, PWSTR*) { return E_NOTIMPL; }
IFACEMETHODIMP FaceLockCredential::GetComboBoxValueCount(DWORD, DWORD*, DWORD*) { return E_NOTIMPL; }
IFACEMETHODIMP FaceLockCredential::GetComboBoxValueAt(DWORD, DWORD, PWSTR*) { return E_NOTIMPL; }

IFACEMETHODIMP FaceLockCredential::GetSubmitButtonValue(DWORD dwFieldID, DWORD* pdwAdjacentTo)
{
    if (!pdwAdjacentTo) return E_POINTER;
    if (dwFieldID != FI_SUBMIT) return E_INVALIDARG;
    *pdwAdjacentTo = FI_LABEL;
    return S_OK;
}

IFACEMETHODIMP FaceLockCredential::SetStringValue(DWORD, PCWSTR) { return E_NOTIMPL; }
IFACEMETHODIMP FaceLockCredential::SetCheckboxValue(DWORD, BOOL) { return E_NOTIMPL; }
IFACEMETHODIMP FaceLockCredential::SetComboBoxSelectedValue(DWORD, DWORD) { return E_NOTIMPL; }
IFACEMETHODIMP FaceLockCredential::CommandLinkClicked(DWORD) { return E_NOTIMPL; }

IFACEMETHODIMP FaceLockCredential::GetSerialization(
    CREDENTIAL_PROVIDER_GET_SERIALIZATION_RESPONSE* pcpgsr,
    CREDENTIAL_PROVIDER_CREDENTIAL_SERIALIZATION* pcpcs,
    PWSTR* ppwszOptionalStatusText,
    CREDENTIAL_PROVIDER_STATUS_ICON* pcpsiOptionalStatusIcon)
{
    if (!pcpgsr || !pcpcs || !ppwszOptionalStatusText || !pcpsiOptionalStatusIcon) {
        return E_POINTER;
    }

    ZeroMemory(pcpcs, sizeof(*pcpcs));
    *pcpgsr = CPGSR_NO_CREDENTIAL_NOT_FINISHED;
    *ppwszOptionalStatusText = nullptr;
    *pcpsiOptionalStatusIcon = CPSI_NONE;

    if (!PipeClient::CheckFace()) {
        SHStrDupW(L"Face not recognized, or FaceLock service is not running.", ppwszOptionalStatusText);
        *pcpsiOptionalStatusIcon = CPSI_ERROR;
        return S_OK;
    }

    // Important: this prototype intentionally does not submit an empty
    // password or fake credential. Windows unlock still requires a valid
    // Windows credential provider path such as Windows Hello, password,
    // certificate, smart card, or a correctly protected packed credential.
    SHStrDupW(
        L"Face recognized. Use Windows password or Windows Hello to unlock.",
        ppwszOptionalStatusText);
    *pcpsiOptionalStatusIcon = CPSI_SUCCESS;
    return S_OK;
}

IFACEMETHODIMP FaceLockCredential::ReportResult(
    NTSTATUS,
    NTSTATUS,
    PWSTR* ppwszOptionalStatusText,
    CREDENTIAL_PROVIDER_STATUS_ICON* pcpsiOptionalStatusIcon)
{
    if (ppwszOptionalStatusText) *ppwszOptionalStatusText = nullptr;
    if (pcpsiOptionalStatusIcon) *pcpsiOptionalStatusIcon = CPSI_NONE;
    return S_OK;
}

FaceLockProvider::FaceLockProvider()
    : m_cRef(1),
      m_cpus(CPUS_INVALID),
      m_pCredProvUserArray(nullptr),
      m_rgpCredentials(nullptr),
      m_dwCredCount(0)
{
    InterlockedIncrement(&g_cRef);
}

FaceLockProvider::~FaceLockProvider()
{
    _ReleaseCredentials();
    if (m_pCredProvUserArray) m_pCredProvUserArray->Release();
    InterlockedDecrement(&g_cRef);
}

IFACEMETHODIMP FaceLockProvider::QueryInterface(REFIID riid, void** ppv)
{
    if (!ppv) return E_POINTER;
    *ppv = nullptr;

    if (riid == IID_IUnknown || riid == IID_ICredentialProvider) {
        *ppv = static_cast<ICredentialProvider*>(this);
        AddRef();
        return S_OK;
    }
    if (riid == IID_ICredentialProviderSetUserArray) {
        *ppv = static_cast<ICredentialProviderSetUserArray*>(this);
        AddRef();
        return S_OK;
    }
    return E_NOINTERFACE;
}

IFACEMETHODIMP_(ULONG) FaceLockProvider::AddRef()
{
    return InterlockedIncrement(&m_cRef);
}

IFACEMETHODIMP_(ULONG) FaceLockProvider::Release()
{
    LONG c = InterlockedDecrement(&m_cRef);
    if (c == 0) delete this;
    return c;
}

IFACEMETHODIMP FaceLockProvider::SetUserArray(ICredentialProviderUserArray* users)
{
    if (m_pCredProvUserArray) m_pCredProvUserArray->Release();
    m_pCredProvUserArray = users;
    if (m_pCredProvUserArray) m_pCredProvUserArray->AddRef();
    return _CreateCredentials();
}

IFACEMETHODIMP FaceLockProvider::SetUsageScenario(
    CREDENTIAL_PROVIDER_USAGE_SCENARIO cpus,
    DWORD)
{
    switch (cpus) {
    case CPUS_UNLOCK_WORKSTATION:
    case CPUS_LOGON:
        m_cpus = cpus;
        return _CreateCredentials();
    default:
        return E_NOTIMPL;
    }
}

IFACEMETHODIMP FaceLockProvider::SetSerialization(
    const CREDENTIAL_PROVIDER_CREDENTIAL_SERIALIZATION*)
{
    return E_NOTIMPL;
}

IFACEMETHODIMP FaceLockProvider::Advise(ICredentialProviderEvents*, UINT_PTR)
{
    return S_OK;
}

IFACEMETHODIMP FaceLockProvider::UnAdvise()
{
    return S_OK;
}

IFACEMETHODIMP FaceLockProvider::GetFieldDescriptorCount(DWORD* pdwCount)
{
    if (!pdwCount) return E_POINTER;
    *pdwCount = FI_COUNT;
    return S_OK;
}

IFACEMETHODIMP FaceLockProvider::GetFieldDescriptorAt(
    DWORD dwIndex,
    CREDENTIAL_PROVIDER_FIELD_DESCRIPTOR** ppcpfd)
{
    if (!ppcpfd) return E_POINTER;
    *ppcpfd = nullptr;
    if (dwIndex >= FI_COUNT) return E_INVALIDARG;

    auto* pfd = reinterpret_cast<CREDENTIAL_PROVIDER_FIELD_DESCRIPTOR*>(
        CoTaskMemAlloc(sizeof(CREDENTIAL_PROVIDER_FIELD_DESCRIPTOR)));
    if (!pfd) return E_OUTOFMEMORY;

    *pfd = g_rgFieldDescriptors[dwIndex];
    HRESULT hr = SHStrDupW(g_rgFieldDescriptors[dwIndex].pszLabel, &pfd->pszLabel);
    if (FAILED(hr)) {
        CoTaskMemFree(pfd);
        return hr;
    }

    *ppcpfd = pfd;
    return S_OK;
}

IFACEMETHODIMP FaceLockProvider::GetCredentialCount(
    DWORD* pdwCount,
    DWORD* pdwDefault,
    BOOL* pbAutoLogonWithDefault)
{
    if (!pdwCount || !pdwDefault || !pbAutoLogonWithDefault) return E_POINTER;
    *pdwCount = m_dwCredCount;
    *pdwDefault = 0;
    *pbAutoLogonWithDefault = FALSE;
    return S_OK;
}

IFACEMETHODIMP FaceLockProvider::GetCredentialAt(
    DWORD dwIndex,
    ICredentialProviderCredential** ppcpc)
{
    if (!ppcpc) return E_POINTER;
    *ppcpc = nullptr;
    if (dwIndex >= m_dwCredCount) return E_INVALIDARG;

    return m_rgpCredentials[dwIndex]->QueryInterface(
        IID_ICredentialProviderCredential,
        reinterpret_cast<void**>(ppcpc));
}

HRESULT FaceLockProvider::_CreateCredentials()
{
    _ReleaseCredentials();

    DWORD count = 1;
    if (m_pCredProvUserArray) {
        DWORD userCount = 0;
        if (SUCCEEDED(m_pCredProvUserArray->GetCount(&userCount)) && userCount > 0) {
            count = userCount;
        }
    }

    m_rgpCredentials = new (std::nothrow) FaceLockCredential*[count];
    if (!m_rgpCredentials) return E_OUTOFMEMORY;
    ZeroMemory(m_rgpCredentials, count * sizeof(FaceLockCredential*));

    for (DWORD i = 0; i < count; ++i) {
        auto* credential = new (std::nothrow) FaceLockCredential();
        if (!credential) continue;

        if (m_pCredProvUserArray) {
            ICredentialProviderUser* user = nullptr;
            if (SUCCEEDED(m_pCredProvUserArray->GetAt(i, &user))) {
                credential->Initialize(user);
                user->Release();
            }
        }

        m_rgpCredentials[m_dwCredCount++] = credential;
    }

    return (m_dwCredCount > 0) ? S_OK : E_OUTOFMEMORY;
}

void FaceLockProvider::_ReleaseCredentials()
{
    if (m_rgpCredentials) {
        for (DWORD i = 0; i < m_dwCredCount; ++i) {
            if (m_rgpCredentials[i]) m_rgpCredentials[i]->Release();
        }
        delete[] m_rgpCredentials;
        m_rgpCredentials = nullptr;
    }
    m_dwCredCount = 0;
}
