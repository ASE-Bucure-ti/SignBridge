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
