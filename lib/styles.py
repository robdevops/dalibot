# key: (button label, short phrase appended to the prompt). Kept in alphabetical order of label: the buttons appear in this order.
# Removing a style leaves its saved images in old records; a press of its button on an old message just refreshes the buttons.
STYLES = {
	'8bit':        ('8-bit', 'as 8-bit pixel art'),
	'anime':       ('Anime', 'as anime art'),
	'birdseye':    ("Bird's eye", "seen from a bird's eye view"),
	'bw':          ('Black & white', 'dramatic black and white'),
	'cartoon':     ('Cartoon', 'as a cartoon'),
	'comicbook':   ('Comic book', 'as a comic book illustration'),
	'picasso':     ('Cubism', 'Picasso-inspired Cubism'), # the button was 'Picasso'; the key stays, so old images still show
	'cyberpunk':   ('Cyberpunk', 'as cyberpunk art'),
	'ega':         ('EGA', 'as EGA 16-color pixel art'),
	'fauvism':     ('Fauvism', 'in the style of Fauvism'),
	'lithograph':  ('Lithograph', 'as a lithograph print'),
	'monet':       ('Monet', 'Monet-inspired'),
	'naive':       ('Naive', 'naive art style'),
	'photo':       ('Photo', 'as a photograph'),
	'popart':      ('Pop art', 'as pop art'),
	'stamp':       ('Rubber stamp', 'as a rubber stamp print'),
	'stencil':     ('Stencil', 'as stencil art'),
	'ukiyoe':      ('Ukiyo-e', 'as a ukiyo-e woodblock print'),
	'vangogh':     ('Van Gogh', 'Van Gogh-inspired'),
	'watercolour': ('Watercolour', 'as a watercolour painting'),
	'wormseye':    ("Worm's eye", "seen from a worm's eye view"),
}

# Phrases of styles that have been removed or renamed: the bot still takes them off an old caption when it has to
# recover the prompt from one, so 'Pablo Picasso' is not sent back to a model that refuses it.
RETIRED_CUES = ['in the style of Pablo Picasso', 'in the style of Salvador Dalí', 'as a hand drawn illustration', 'as a pencil sketch',
	'as a tattoo design', 'as an oil painting', 'in the style of Cubism', 'in the style of Claude Monet', 'in the style of Vincent van Gogh', 'as a 3D render', 'in black & white']

# Buttons that change the camera angle, not the art style: the prompt keeps its own style words (an oil painting stays
# an oil painting, seen from above), and variations don't use them as a style.
VIEWPOINTS = {'birdseye', 'wormseye'}

import re, unicodedata

def fold(text):
	"""Lower-case, strip accents and spell out '&', so 'Dalí' matches 'Dali', 'Photo' matches 'PHOTOGRAPH' and
	'Black & white' matches 'black and white'."""
	text = ''.join(c for c in unicodedata.normalize('NFKD', text) if not unicodedata.combining(c)).casefold()
	return re.sub(r'\s*&\s*', ' and ', text)

def contains_label(text, label):
	return fold(label) in fold(text)

# The button text must appear in the prompt (a substring: "Photo" is in "as a photograph"),
# so what you press is what the model is told. Fail at start-up if an edit breaks that.
for _key, (_label, _cue) in STYLES.items():
	assert contains_label(_cue, _label), f"style {_key!r}: button text {_label!r} is not in its phrase {_cue!r}"

def with_style(prompt, style, fix=None):
	"""prompt + the style phrase, checked to contain the button text.
	If it doesn't, fix(prompt, label) (a model) gets one chance to repair it, and as a last resort we append the label."""
	label, cue = STYLES[style]
	styled = prompt.rstrip(' .,;:!?') + ', ' + cue # no 'alleyway., as stencil art'
	if not contains_label(styled, label) and fix:
		styled = fix(styled, label) or styled
	if not contains_label(styled, label):
		styled += ', ' + label
	return styled
