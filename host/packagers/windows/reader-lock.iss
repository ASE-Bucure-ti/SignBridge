// Same create-or-defer gate as InstanceLock. The OS releases the successful
// handle on exit, including on cancelled setup. Never terminate a signing host.
#ifndef ReaderGate
  #define ReaderGate "Global\SignBridge.NativeHost"
#endif
function HostMutex(Attributes: Integer; Owner: Boolean; Name: String): THandle;
  external 'CreateMutexW@kernel32.dll stdcall';
function ReleaseHandle(Handle: THandle): Boolean;
  external 'CloseHandle@kernel32.dll stdcall';

function InitializeSetup(): Boolean;
var
  Gate: THandle;
  I: Integer;
begin
  Result := False;
  for I := 1 to 40 do
  begin
    Gate := HostMutex(0, False, '{#ReaderGate}');
    if Gate <> 0 then
    begin
      if DLLGetLastError() <> 183 then
      begin
        Result := True;
        Exit;
      end;
      ReleaseHandle(Gate);
    end;
    Sleep(250);
  end;
  SuppressibleMsgBox('SignBridge is busy. Finish signing before updating.', mbInformation, MB_OK, IDOK);
end;

// Since 1.1.1 the reader can be free while the old image is still mapped.
// Check the actual target, without truncating it, before copying ANY files.
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ExePath: String;
  Probe: TFileStream;
  I: Integer;
begin
  Result := '';
  ExePath := ExpandConstant('{app}\{#MyAppExeName}');
  for I := 1 to 40 do
  begin
    if not FileExists(ExePath) then Exit;
    try
      Probe := TFileStream.Create(ExePath, fmOpenReadWrite or fmShareExclusive);
      Probe.Free;
      Exit;
    except
      Sleep(250);
    end;
  end;
  Result := 'SignBridge is still running or its executable is not writable. Try updating later.';
end;
