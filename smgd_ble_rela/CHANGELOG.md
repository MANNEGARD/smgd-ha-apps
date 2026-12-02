# Ändringar

## 0.1.0
Första versionen. Utgående agent som låter SMGD Portals BLE-panel (`smgd.se/android`) nå SMGD
Home-åtkomstens BLE-verktyg (`las_ble_*`, `andra_ble_*`) utan att öppna hemnätet: reläet long-pollar
portalen efter jobb och utför dem mot åtkomst-addonet lokalt. Inga behörigheter, inga portar,
bara utgående HTTP; addon-token stannar i hemmet.
