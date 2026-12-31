"""Copy chosen photos to a folder. The originals are only read, nothing at the target is overwritten."""
import errno
import os
import shutil

from . import hashing, journal


def copy_to(paths, folder: str, progress=lambda *a: None, cancel=None) -> dict:
    if not os.path.isdir(folder):
        raise ValueError("That folder is not there")
    done = failed = 0
    for i, p in enumerate(paths, 1):
        if cancel is not None and cancel.is_set():
            break
        dst = journal.unique_dest(os.path.join(folder, os.path.basename(p)))
        tmp = f"{dst}.{os.getpid()}.pvtmp"
        try:
            h = hashing.copy_with_hash(p, tmp, cancel)
            if hashing.full_hash(tmp, cancel) != h:
                raise OSError(f"verification failed: {p}")
            shutil.copystat(p, tmp)
            os.rename(tmp, dst)
        except InterruptedError:
            break
        except OSError as e:
            if e.errno == errno.ENOSPC or not os.path.isdir(folder):
                raise OSError(f"{done} of {len(paths)} copied, then the folder was full or gone") from None
            failed += 1  # one unreadable photo does not stop the others
            continue
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        done += 1
        progress(i, len(paths), f"Copying {i:,}/{len(paths):,}")
    return {"exported": done, "asked": len(paths), "failed": failed, "folder": folder}
