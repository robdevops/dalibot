// Localisation demo: ONE compiled story; each line and choice carries "#id:"; the text shown
// comes from a per-language ICU MessageFormat table, filled with the story's variables.
// Word order and plurals are the translator's, and saves work across languages.
import { Compiler } from 'inkjs/full';
import { Story } from 'inkjs';
import { IntlMessageFormat } from 'intl-messageformat';

const src = `VAR battery = 1
VAR player = "Sam"
it's on {battery}% #id:l1
* [Wire the battery to the lamp #id:c1]
    {battery} minutes left, {player} #id:l2
    -> END
* [Get back inside #id:c2]
    -> END
`;
// What `chatsim i18n extract` would produce for English, plus what translators send back
const tables = {
  en: { l1: "it's on {battery}%", c1: 'Wire the battery to the lamp', c2: 'Get back inside',
        l2: '{battery, plural, one {# minute} other {# minutes}} left, {player}' },
  'zh-Hans': { l1: '电量还剩 {battery}%', c1: '把电池接到灯上', c2: '回屋里去', l2: '{player}，还剩{battery}分钟' },
  de: { l1: 'Akku: {battery} %', c1: 'Die Batterie an die Lampe anschließen', c2: 'Zurück ins Haus',
        l2: 'Noch {battery, plural, one {# Minute} other {# Minuten}}, {player}' },
  es: { l1: 'batería al {battery} %', c1: 'Conectar la batería a la lámpara', c2: 'Volver adentro',
        l2: '{battery, plural, one {queda # minuto} other {quedan # minutos}}, {player}' },
  fr: { l1: 'batterie à {battery} %', c1: 'Brancher la batterie sur la lampe', c2: 'Rentrer',
        l2: 'plus que {battery, plural, one {# minute} other {# minutes}}, {player}' },
};

const json = new Compiler(src).Compile().ToJson();
const lineId = (tags) => (tags ?? []).find((t) => t.startsWith('id:'))?.slice(3).trim();

for (const locale of Object.keys(tables)) {
  const story = new Story(json);
  // Placeholders read the story's variables as they are when the line is shown
  const vars = new Proxy({}, {
    has: (_, name) => story.variablesState[name] !== undefined,
    get: (_, name) => story.variablesState[name],
  });
  const say = (id) => new IntlMessageFormat(tables[locale][id], locale).format(vars);
  const out = [];
  while (story.canContinue) { story.Continue(); out.push(say(lineId(story.currentTags))); }
  out.push('[' + story.currentChoices.map((c) => say(lineId(c.tags))).join(' | ') + ']');
  story.ChooseChoiceIndex(0);
  while (story.canContinue) { story.Continue(); out.push(say(lineId(story.currentTags))); }
  console.log(locale.padEnd(8), out.join('  ·  '));
}
