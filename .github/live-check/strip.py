# The results are saved in a public place, so nothing goes in that looks like a key.
import pathlib, re, sys
KEY = re.compile(r"(?i)secret|password|token=|bearer|cookie|(?<![0-9a-z])(?=[0-9a-z_+/=-]*[0-9])(?=[0-9a-z_+/=-]*[a-z])[0-9a-z_+/=]{24,}")
for file in pathlib.Path(sys.argv[1]).rglob("*"):
    if file.is_file():
        lines = file.read_text(errors="replace").splitlines()
        file.write_text("\n".join("[left out]" if KEY.search(line.replace("_", " ")) else line for line in lines[:120]) + "\n")
