[Setup]
AppName=Remote Radio Galvarino
AppVersion=2.0.0
AppPublisher=Remote Radio Galvarino
DefaultDirName={autopf}\Remote Radio Galvarino
DefaultGroupName=Remote Radio Galvarino
LicenseFile=LICENSE
OutputDir=installer_output
OutputBaseFilename=RemoteRadioGalvarino_Setup
Compression=lzma
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog

[Languages]
Name: "spanish"; MessagesFile: "compiler:Languages\Spanish.isl"

[Tasks]
Name: "desktopicon"; Description: "Crear un acceso directo en el escritorio"; GroupDescription: "Accesos directos:"

[Files]
Source: "dist\RemoteRadioGalvarino.exe"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\Remote Radio Galvarino"; Filename: "{app}\RemoteRadioGalvarino.exe"
Name: "{autodesktop}\Remote Radio Galvarino"; Filename: "{app}\RemoteRadioGalvarino.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\RemoteRadioGalvarino.exe"; Description: "Iniciar Remote Radio Galvarino"; Flags: nowait postinstall skipifsilent
