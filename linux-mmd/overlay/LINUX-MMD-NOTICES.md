# Linux MMD candidate notices

- Linux read leases and namespace monitoring use Blenderctl’s GPL-3.0-or-later
  `tools/blenderctl/linux_file_guard.py` from the qualified [workflow read guard](https://github.com/tsist/blenderctl/pull/9)
  (upstream file SHA-256 `aa4e5dc02841b07233e131da64492119ce049a93d4600b4f035833a8651615b6`).
  The only change to that file is the import of its local Failure exception adapter.
