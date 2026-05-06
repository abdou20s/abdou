#include "ClassFactory.h"

#include <new>

#include "FaceLockProvider.h"

extern LONG g_cRef;

FaceLockClassFactory::FaceLockClassFactory()
    : m_cRef(1)
{
    InterlockedIncrement(&g_cRef);
}

FaceLockClassFactory::~FaceLockClassFactory()
{
    InterlockedDecrement(&g_cRef);
}

IFACEMETHODIMP FaceLockClassFactory::QueryInterface(REFIID riid, void** ppv)
{
    if (!ppv) return E_POINTER;
    *ppv = nullptr;

    if (riid == IID_IUnknown || riid == IID_IClassFactory) {
        *ppv = static_cast<IClassFactory*>(this);
        AddRef();
        return S_OK;
    }
    return E_NOINTERFACE;
}

IFACEMETHODIMP_(ULONG) FaceLockClassFactory::AddRef()
{
    return InterlockedIncrement(&m_cRef);
}

IFACEMETHODIMP_(ULONG) FaceLockClassFactory::Release()
{
    LONG c = InterlockedDecrement(&m_cRef);
    if (c == 0) delete this;
    return c;
}

IFACEMETHODIMP FaceLockClassFactory::CreateInstance(
    IUnknown* pUnkOuter, REFIID riid, void** ppv)
{
    if (!ppv) return E_POINTER;
    *ppv = nullptr;

    if (pUnkOuter) return CLASS_E_NOAGGREGATION;

    auto* provider = new (std::nothrow) FaceLockProvider();
    if (!provider) return E_OUTOFMEMORY;

    HRESULT hr = provider->QueryInterface(riid, ppv);
    provider->Release();
    return hr;
}

IFACEMETHODIMP FaceLockClassFactory::LockServer(BOOL fLock)
{
    if (fLock) {
        InterlockedIncrement(&g_cRef);
    } else {
        InterlockedDecrement(&g_cRef);
    }
    return S_OK;
}
