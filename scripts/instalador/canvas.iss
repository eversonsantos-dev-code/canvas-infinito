; Gerado/consumido por construir.py: ISCC /DStage=... /DGit=... /DOut=...
#define Nome "Canvas Infinito"
[Setup]
AppId={{7C1A5E52-3B0D-4F55-9A41-CA17A5000001}
AppName={#Nome}
AppVersion={#Versao}
DefaultDirName={localappdata}\CanvasInfinito
DefaultGroupName={#Nome}
PrivilegesRequired=lowest
OutputDir={#Out}
OutputBaseFilename=CanvasInfinito-Setup
SetupIconFile={#Stage}\app\workspace\canvas\canvas-app.ico
UninstallDisplayIcon={app}\app\workspace\canvas\canvas-app.ico
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
DisableProgramGroupPage=yes
[Languages]
Name: "pt"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"
[Files]
Source: "{#Stage}\python\*"; DestDir: "{app}\python"; Flags: recursesubdirs ignoreversion
Source: "{#Stage}\app\*"; DestDir: "{app}\app"; Flags: recursesubdirs ignoreversion
Source: "{#Git}"; DestDir: "{tmp}"; DestName: "git-setup.exe"; Flags: deleteafterinstall; Check: not GitInstalado
[Icons]
Name: "{userdesktop}\{#Nome}"; Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\app\workspace\canvas\app_canvas.py"""; WorkingDir: "{app}\app\workspace\canvas"; IconFilename: "{app}\app\workspace\canvas\canvas-app.ico"
Name: "{userprograms}\{#Nome}"; Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\app\workspace\canvas\app_canvas.py"""; WorkingDir: "{app}\app\workspace\canvas"; IconFilename: "{app}\app\workspace\canvas\canvas-app.ico"
[Run]
Filename: "{tmp}\git-setup.exe"; Parameters: "/VERYSILENT /NORESTART /NOCANCEL /SP-"; StatusMsg: "Instalando o Git for Windows (terminal do canvas)..."; Check: not GitInstalado
Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\app\workspace\canvas\app_canvas.py"""; WorkingDir: "{app}\app\workspace\canvas"; Description: "Abrir o Canvas Infinito"; Flags: postinstall nowait skipifsilent
[UninstallRun]
Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\app\workspace\canvas\app_canvas.py"" --parar"; Flags: runhidden; RunOnceId: "parar"
[Code]
function GitInstalado: Boolean;
begin
  Result := FileExists(ExpandConstant('{commonpf}\Git\bin\bash.exe')) or FileExists(ExpandConstant('{commonpf64}\Git\bin\bash.exe'));
end;
procedure CurStepChanged(S: TSetupStep);
var R: Integer;
begin
  // daemon vivo segura os arquivos: para antes de copiar a versao nova
  if (S = ssInstall) and FileExists(ExpandConstant('{app}\python\pythonw.exe')) then
    Exec(ExpandConstant('{app}\python\pythonw.exe'), ExpandConstant('"{app}\app\workspace\canvas\app_canvas.py" --parar'), '', SW_HIDE, ewWaitUntilTerminated, R);
end;
