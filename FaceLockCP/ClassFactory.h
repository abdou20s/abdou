#pragma once

#include <unknwn.h>
#include <windows.h>

class FaceLockClassFactory : public IClassFactory
{
public:
    FaceLockClassFactory();
    ~FaceLockClassFactory();

    IFACEMETHODIMP QueryInterface(REFIID riid, void** ppv) override;
    IFACEMETHODIMP_(ULONG) AddRef() override;
    IFACEMETHODIMP_(ULONG) Release() override;

    IFACEMETHODIMP CreateInstance(IUnknown* pUnkOuter, REFIID riid, void** ppv) override;
    IFACEMETHODIMP LockServer(BOOL fLock) override;

private:
    LONG m_cRef;
};
