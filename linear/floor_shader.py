"""Procedural ASCII sprites for the six crew stations."""


HATS = (' .[=]. ', '  /^\\  ', ' _/V\\_ ', ' .---. ', '  /|_  ', '  _T_  ')
CAPS = ('.[=].', ' /^\\ ', '_/V\\_', '.---.', ' /|_ ', ' _T_ ')
PROPS = ('+', '/', '*', '#', '>', '?')
ALLOYS = ('ice', 'gold', 'pink', 'violet', 'good', 'accent')
MIRROR = str.maketrans('/\\()[]{}<>', '\\/)(][}{><')
GAIT = (' /   \\ ', '  /_|  ', ' |   / ', '  \\_|  ')
SHORT_GAIT = ('/   \\', ' /_| ', '|   /', ' \\_| ')


def sprite(index, state, tick, *, walking, facing, compact):
    width = 5 if compact else 7
    stride = walking and state in ('working', 'waiting', 'idle')
    phase = (tick + index) % 4
    offline = state == 'offline'
    blink = state in ('working', 'waiting', 'idle') and (tick + 3 * index) % 19 == 18
    eyes = {'offline': 'x', 'unknown': '?', 'waiting': 'o', 'idle': 'o'}.get(state, 'O')
    eyes = '-' if blink else eyes
    far_eye = 'o' if eyes == 'O' else eyes
    face = f'[{far_eye}.{eyes}]'
    prop = PROPS[index]
    if compact:
        feet = ' ._. ' if offline else SHORT_GAIT[phase] if stride else ' | | '
        rows = (CAPS[index], face, feet[:2] + prop + feet[3:])
    else:
        feet = ' .___. ' if offline else GAIT[phase] if stride else '  |_|  '
        arm = '/' if stride and phase in (0, 3) else '|'
        rows = (HATS[index], f' {face} ', f'{arm}#={prop}=#>', feet,
                '  ...  ' if stride and phase in (1, 3) else ' ..... ')

    lamp = (tick // 2 + index) % 4 - 1 if stride else 0
    rendered = []
    for y, row in enumerate(rows):
        if facing == -1:
            row = row[::-1].translate(MIRROR)
        pixels = []
        for x, glyph in enumerate(row):
            reflect = x if facing == 1 else width - 1 - x
            light = 8 - 2 * y - abs(reflect - (1 + lamp))
            if glyph == ' ':
                style = 'normal'
            elif y == 1 and reflect in (width // 2 - 1, width // 2 + 1):
                style = {'offline': 'bad', 'unknown': 'violet', 'waiting': 'gold'}.get(state, 'ice')
            elif y == len(rows) - 1 and not compact:
                style = 'dim'
            elif offline:
                style = 'muted' if light >= 4 else 'dim'
            elif y == 0:
                style = 'heading' if light >= 7 else ALLOYS[index] if light >= 4 else 'muted'
            else:
                style = ALLOYS[index] if light >= 4 else 'panel' if light >= 2 else 'muted'
                if y == 2 and not compact and reflect in (1, 2, 4, 5):
                    glyph = '#=:-'[max(0, min(3, (6 - light) // 2))]
            pixels.append((glyph, style))
        rendered.append(tuple(pixels))
    return tuple(rendered)
