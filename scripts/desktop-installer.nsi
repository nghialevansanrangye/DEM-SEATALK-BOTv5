Unicode True
!include "MUI2.nsh"
Name "DEM Workspace"
OutFile "..\dist\DEM Workspace Setup.exe"
InstallDir "$LOCALAPPDATA\Programs\DEM Workspace"
RequestExecutionLevel user
SetCompressor /SOLID lzma
!ifndef RELEASE_DIR
!define RELEASE_DIR "..\dist\DEM Workspace"
!endif
Icon "..\assets\dem-workspace.ico"
!define MUI_ABORTWARNING
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_RUN "$INSTDIR\DEM Workspace.exe"
!define MUI_FINISHPAGE_RUN_TEXT "Mở DEM Workspace"
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "Vietnamese"
VIProductVersion "1.0.0.0"
VIAddVersionKey "ProductName" "DEM Workspace"
VIAddVersionKey "FileDescription" "DEM Workspace Setup (Beta)"
VIAddVersionKey "FileVersion" "1.0.0-beta.31"
VIAddVersionKey "LegalCopyright" "DEM Workspace"

Section "DEM Workspace"
  SetShellVarContext current
  SetOutPath "$INSTDIR"
  File /r "${RELEASE_DIR}\*.*"
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  CreateDirectory "$SMPROGRAMS\DEM Workspace"
  CreateShortcut "$SMPROGRAMS\DEM Workspace\DEM Workspace.lnk" "$INSTDIR\DEM Workspace.exe"
  CreateShortcut "$DESKTOP\DEM Workspace.lnk" "$INSTDIR\DEM Workspace.exe"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\DEMWorkspace" "DisplayName" "DEM Workspace"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\DEMWorkspace" "DisplayVersion" "1.0.0-beta.31"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\DEMWorkspace" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\DEMWorkspace" "DisplayIcon" "$INSTDIR\DEM Workspace.exe"
  WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\DEMWorkspace" "NoModify" 1
  WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\DEMWorkspace" "NoRepair" 1
SectionEnd

Section "Uninstall"
  SetShellVarContext current
  Delete "$DESKTOP\DEM Workspace.lnk"
  Delete "$SMPROGRAMS\DEM Workspace\DEM Workspace.lnk"
  RMDir "$SMPROGRAMS\DEM Workspace"
  Delete "$INSTDIR\DEM Workspace.exe"
  RMDir /r "$INSTDIR\_internal"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
  DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\DEMWorkspace"
  ; User data in LOCALAPPDATA\DEM Workspace is deliberately retained.
SectionEnd

