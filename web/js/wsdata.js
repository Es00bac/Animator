// Design workspaces: where each kind of thing is made. Mirrors model.WORKSPACES on the server (a kind belongs to exactly one
// design workspace; the Script desk, which may create every kind, is not one of them). Data only, so director.js, library.js and workspaces.js can share it without importing each other.

// {name} in a shortcut is replaced with the open item's name. `quickNew` shortcuts fill the box of a new-item conversation,
// `quickItem` those of a conversation about one item.
export const WORKSPACES = {
  character: {
    label: 'Characters', one: 'character', kinds: ['character', 'composite'],
    example: 'e.g. Mara, a tired detective in her late 30s, tall and lanky, messy brown hair, kind tired eyes',
    intro: 'Describe who they are: age, build, face, hair, manner. Their body and rig (height, proportions, markers) are set here too. Clothes are separate: they are made in Outfits.',
    quickNew: [['Describe a character', 'I want a new character. Here is who they are: ']],
    quickItem: [['Change the look', 'Change how {name} looks: '], ['Change the body', 'Change {name}’s body and proportions (height, head size, build, or a chibi, penguin or duck shape): '],
      ['Add a marker', 'Add a marker to {name} (an implant, jewelry or a mark that must show on the mannequin): '], ['Draw the missing views', 'Draw the missing views of {name}’s reference sheet.'],
      ['Cast a voice', 'Pick a voice for {name} that fits how they look and sound: search the account’s voices (or design one from their description) and let me audition the options. ']],
  },
  outfit: {
    label: 'Outfits', one: 'outfit', kinds: ['outfit'],
    example: 'e.g. navy school uniform: blazer, pleated skirt, red ribbon',
    intro: 'Describe the clothes only, as garments: cut, colors, fabric, details. Put them on a character with “Dress…” in the list.',
    quickNew: [['Describe an outfit', 'I want a new outfit. Here is what it looks like: ']],
    quickItem: [['Change the design', 'Change the design of {name}: '], ['Draw the missing views', 'Draw the missing views of {name}’s reference sheet.'], ['Make a variant', 'Make a variant of {name}: ']],
  },
  accessory: {
    label: 'Accessories', one: 'accessory', kinds: ['accessory'],
    example: 'e.g. round gold glasses with thin frames',
    intro: 'Describe one small worn item: hats, glasses, bags, jewelry. Say how it is usually worn.',
    quickNew: [['Describe an accessory', 'I want a new accessory. Here is what it looks like: ']],
    quickItem: [['Change the design', 'Change the design of {name}: '], ['Draw the missing views', 'Draw the missing views of {name}’s reference sheet.'], ['Make a variant', 'Make a variant of {name}: ']],
  },
  prop: {
    label: 'Props', one: 'prop', kinds: ['prop', 'furniture'],
    example: 'e.g. a chipped white coffee mug with a faded blue stripe',
    intro: 'Describe an object that characters hold, use or sit on: shape, material, wear, size compared with a hand.',
    quickNew: [['Describe a prop', 'I want a new prop. Here is what it looks like: '], ['Describe a piece of furniture', 'I want a new piece of furniture. Here is what it looks like: ']],
    quickItem: [['Change the design', 'Change the design of {name}: '], ['Draw the missing views', 'Draw the missing views of {name}’s reference sheet.'], ['Make a variant', 'Make a variant of {name}: ']],
  },
  environment: {
    label: 'Environments', one: 'environment', kinds: ['environment', 'architecture'],
    example: 'e.g. a city rooftop at dusk with water tanks and warm window lights',
    intro: 'Describe a place: what it is, the time of day, the mood, what fills it. Its floor plan (walls, rooms, streets, trees) builds the 3D layout used to stage shots.',
    quickNew: [['Describe an environment', 'I want a new environment. Here is the place: '], ['Describe a building style', 'I want a new architecture style. Here is what the buildings look like: ']],
    quickItem: [['Change the place', 'Change {name}: '], ['Sketch the floor plan', 'Sketch a floor plan for {name}: walls, rooms, props and a few named camera positions. '],
      ['Draw the missing views', 'Draw the missing views of {name}’s reference sheet.']],
  },
  // The server also has a style workspace; the interface does not offer it yet (styles are still managed from the Studio library).
  style: { label: 'Styles', one: 'style', kinds: ['style'], hidden: true },
  // The Script workspace is a desk, not a place where things live: its director may create every kind (it breaks the screenplay
  // down), but each item belongs to the workspace of its kind. Its screen is script.js, not the item screen of the others.
  script: { label: 'Script', one: 'script', desk: true, kinds: ['character', 'composite', 'outfit', 'accessory', 'prop', 'furniture', 'architecture', 'environment', 'style'] },
};

// The switcher's order (after Studio).
export const ORDER = ['script', 'character', 'outfit', 'accessory', 'prop', 'environment'];
export const workspaceOfKind = (kind) => ORDER.find((w) => !WORKSPACES[w].desk && WORKSPACES[w].kinds.includes(kind)) || null;
// Kinds whose workspace shows the floor-plan area (the plan editor mounts there; see ws-center.js).
export const PLAN_KINDS = ['environment'];
// Kinds that have a body and markers (the guide mannequin).
export const BODY_KINDS = ['character', 'composite'];
