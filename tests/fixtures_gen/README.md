Generators for the Rust parity fixtures on branch main (fixtures/*.json).

Run from an extracted copy of this branch with an isolated HOME:

    git archive python | tar -x -C "$SCRATCH/py"
    cd "$SCRATCH/py" && HOME="$SCRATCH/home" python tests/fixtures_gen/<name>.py <out-dir>
