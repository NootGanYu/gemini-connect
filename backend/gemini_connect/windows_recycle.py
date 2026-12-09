"""Recycle one regular file and retain its contents until Explorer confirms receipt."""
import os
import uuid

import pythoncom
from send2trash.win.IFileOperationProgressSink import FileOperationProgressSink
from win32com.server.exception import COMException
from win32com.shell import shell, shellcon


class RecycleReceipt(FileOperationProgressSink):
    received = False

    def PreDeleteItem(self, flags, item):
        if not flags & shellcon.TSF_DELETE_RECYCLE_IF_POSSIBLE:
            raise COMException(desc="Permanent deletion is disabled.", scode=-2147467260)

    def PostDeleteItem(self, flags, item, result, recycled):
        self.received = result >= 0 and recycled is not None


def recycle(path):
    # Some volumes and owner policies disable recycling. Keep a second name
    # for the original file until the Shell returns its Recycle Bin item.
    backup = path.with_name(".bridge-recycle-" + uuid.uuid4().hex)
    pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)
    try:
        op = pythoncom.CoCreateInstance(shell.CLSID_FileOperation, None, pythoncom.CLSCTX_INPROC_SERVER,
                                       shell.IID_IFileOperation)
        op.SetOperationFlags(shellcon.FOF_SILENT | shellcon.FOF_NOCONFIRMATION | shellcon.FOF_NOERRORUI
                             | shellcon.FOFX_EARLYFAILURE | 0x00080000 | 0x20000000)
        receipt = RecycleReceipt()
        sink = pythoncom.WrapObject(receipt, shell.IID_IFileOperationProgressSink)
        item = shell.SHCreateItemFromParsingName(str(path), None, shell.IID_IShellItem)
        os.link(path, backup)
        try:
            op.DeleteItem(item, sink)
            op.PerformOperations()
            if op.GetAnyOperationsAborted() or not receipt.received:
                raise OSError("Windows did not confirm receipt in the Recycle Bin.")
        except BaseException:
            if not path.exists():
                backup.rename(path)
            elif path.samefile(backup):
                backup.unlink()
            else:
                raise OSError(f"The destination changed. The original file is preserved at {backup}.")
            raise
        else:
            backup.unlink()
    finally:
        pythoncom.CoUninitialize()
