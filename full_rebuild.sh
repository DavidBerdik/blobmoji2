#!/usr/bin/env bash

set -e
set -v

# We have to have hb-subset on PATH
which hb-subset

# Build the CBDT font

rm -rf venv  # in case you have an old borked venv!
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
pip install cairosvg

rm -rf emojicompat
git clone https://github.com/googlefonts/emojicompat.git
pip install emojicompat/

# Generate PNGs
python gen_pngs.py

# Validation
python size_check.py
rm -rf build/* build/.* && time make -j 48
# Should take 2-3 minutes to create noto-emoji/NotoColorEmoji.ttf

mv *.ttf fonts/

# make noflags CBDT font
rm -f fonts/NotoColorEmoji-noflags.ttf
python drop_flags.py fonts/NotoColorEmoji.ttf

# Build the COLRv1 font (slow)

python colrv1_generate_configs.py
git diff colrv1/*.toml

# Compile the fonts
# Should take ~20 minutes
(cd colrv1 && rm -rf build/ && time nanoemoji *.toml)
cp colrv1/build/NotoColorEmoji.ttf fonts/Noto-COLRv1.ttf
cp colrv1/build/NotoColorEmoji-noflags.ttf fonts/Noto-COLRv1-noflags.ttf

# Post-process them
python colrv1_postproc.py

# Build the COLRv0 font (staged SVGs + nanoemoji)
time python colrv0_stage_svgs.py --disjoint-same-paint-merge
python colrv0_measure.py --staged --require-under-limit
python colrv0_generate_configs.py

(cd colrv0 && rm -rf build/ && time nanoemoji *.toml)
cp colrv0/build/NotoColorEmoji.ttf fonts/Noto-COLRv0.ttf
cp colrv0/build/NotoColorEmoji-noflags.ttf fonts/Noto-COLRv0-noflags.ttf

python colrv0_postproc.py
python colrv0_measure.py --font fonts/Noto-COLRv0.ttf --font fonts/Noto-COLRv0-noflags.ttf --require-under-limit

# Produce emojicompat variants
# Add support for new sequences per https://github.com/googlefonts/emojicompat#support-new-unicode-sequences

pushd fonts
cp NotoColorEmoji.ttf NotoColorEmoji-emojicompat.ttf
cp Noto-COLRv1.ttf Noto-COLRv1-emojicompat.ttf
cp Noto-COLRv0.ttf Noto-COLRv0-emojicompat.ttf
emojicompat --op setup --font NotoColorEmoji-emojicompat.ttf
emojicompat --op setup --font Noto-COLRv1-emojicompat.ttf
emojicompat --op setup --font Noto-COLRv0-emojicompat.ttf
emojicompat --op check --font NotoColorEmoji-emojicompat.ttf
emojicompat --op check --font Noto-COLRv1-emojicompat.ttf
emojicompat --op check --font Noto-COLRv0-emojicompat.ttf
popd

hb-subset --unicodes-file=flags-only-unicodes.txt \
   --output-file=fonts/NotoColorEmoji-flagsonly.ttf \
   fonts/NotoColorEmoji.ttf
python update_flag_name.py
