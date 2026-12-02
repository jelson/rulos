#!/usr/bin/env python3
#
# Update an STM32's firmware over USB with dfu-util, the way an end user
# does. App-agnostic: importable library plus a thin CLI.
#
#   import dfuflash
#   dfuflash.update("firmware.bin", "1209:71c4")
#
#   dfuflash.py firmware.bin --id 1209:71c4
#
# Every RULOS app built with the usb-cdc-stm32 peripheral carries a DFU
# runtime interface. One dfu-util command, given both the app's USB id
# and the ROM bootloader's, finds the running device, detaches it into
# the chip's ROM bootloader, waits for it to re-enumerate, writes the
# image and restarts into it. A device left in its bootloader by an
# interrupted update matches the second id, so the same command resumes.

import argparse
import os
import shutil
import subprocess
import sys

# the USB id every ST ROM bootloader enumerates with
ROM_DFU_USB_ID = "0483:df11"
FLASH_ORIGIN = 0x08000000

# dfu-util prints this once the whole image has been written
DOWNLOAD_COMPLETE = "File downloaded successfully"


def unavailable():
    """Why update() cannot run on this host, or None if it can."""
    if shutil.which("dfu-util") is None:
        return "dfu-util is not installed"
    return None


def command(binpath, runtime_usb_id):
    """The update command, as an argument list. dfu-util needs raw USB
    access, hence sudo unless already root."""
    sudo = [] if os.geteuid() == 0 else ["sudo"]
    return sudo + [
        "dfu-util",
        "-d",
        f"{runtime_usb_id},{ROM_DFU_USB_ID}",
        "-a",
        "0",
        "-s",
        f"0x{FLASH_ORIGIN:08x}:leave",
        "-D",
        binpath,
    ]


def update(binpath, runtime_usb_id):
    """Write the image at binpath to the device whose running firmware
    has the USB id runtime_usb_id ("vid:pid"), and restart into it.
    Raises RuntimeError unless dfu-util reports the download complete.

    A successful update still makes dfu-util print "Error during
    download get_status" and exit 74: the ROM bootloader restarts into
    the new image the moment it is told to leave, so it never answers
    the final status request. The download-complete line is the success
    signal; confirming that the new firmware runs is the caller's job."""
    cmd = command(binpath, runtime_usb_id)
    print(f"  $ {' '.join(cmd)}")
    p = subprocess.run(cmd, capture_output=True, text=True)
    if DOWNLOAD_COMPLETE not in p.stdout:
        tail = "\n".join((p.stdout + p.stderr).strip().splitlines()[-6:])
        raise RuntimeError(f"dfu-util did not complete the download (exit {p.returncode}):\n{tail}")


def main():
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("bin", help="raw firmware image to write")
    p.add_argument("--id", required=True, help="the running firmware's USB id, as vid:pid")
    args = p.parse_args()
    why = unavailable()
    if why is not None:
        sys.exit(why)
    try:
        update(args.bin, args.id)
    except RuntimeError as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
