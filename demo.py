"""Create new original synthetic PDFs and self-contained offline review reports."""
import argparse
import pathlib
import subprocess
import sys
from test_folio import make_fixture

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("new_path",help="New directory; refuses to overwrite an existing directory")
    out=pathlib.Path(parser.parse_args().new_path)
    out.mkdir(exist_ok=False,parents=False)
    entry=pathlib.Path(__file__).with_name("folio.py")
    for name,errors,expected in [
        ("clean",{},0),("stale",{"stale_locator":True},1),
        ("occluded",{"hidden_heading":True},1)]:
        pdf=make_fixture(out/(name+".pdf"),**errors)
        args=[sys.executable,str(entry),str(pdf),"--contents","1","--numbering","labels",
              "--check-footer","--expect-links","--expect-bookmarks","--visuals"]
        for kind in ("json","html"):
            result=subprocess.run(args+["--format",kind],capture_output=True,check=False)
            if result.returncode!=expected:
                raise RuntimeError(f"{name}/{kind}: {result.stderr.decode(errors='replace')}")
            (out/(name+"."+kind)).write_bytes(result.stdout)
    print("Synthetic demo reports generated in",out)

if __name__=="__main__":main()
