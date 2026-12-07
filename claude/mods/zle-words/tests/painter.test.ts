import type {PromptBox, PromptEditInput} from 'claude-code';
import {expect, mock, test} from 'claude-code/testing';
import type {Engine} from 'claude-code/testing';

function ctrlW(text: string): PromptEditInput {
  return {
    origin: {kind: 'composer'},
    key: {key: 'w', ctrl: true},
    text,
    cursor: text.length,
    start: text.length,
    end: text.length,
    inputText: '',
  };
}

function edit($: Engine, input: PromptEditInput): Promise<PromptBox> {
  // The kit answers $.prompt.edit at runtime but its typings leave the call out.
  const prompt = $.prompt as unknown as {
    edit(e: PromptEditInput): Promise<PromptBox>;
  };
  return prompt.edit(input);
}

test('the first word key paints once with a decoration, then clears it', async ($, on) => {
  mock.env(on, {WORDCHARS: ''});
  on('prompt.read', () => ({value: {text: '修改分词规则', cursor: 6}}));
  const painted: number[] = [];
  on('prompt.paint', (_$, e) => {
    painted.push(e.decorations.length);
    return {value: {isPainted: true, text: e.text ?? '', cursor: 0}};
  });
  expect((await edit($, ctrlW('修改分词规则'))).text).toBe('修改分词');
  await edit($, ctrlW('修改分词'));
  expect(painted).toEqual([1, 0]);
});

test('a failed paint does not stop the edit', async ($, on) => {
  mock.env(on, {WORDCHARS: ''});
  on('prompt.read', () => ({value: {text: '修改分词规则', cursor: 6}}));
  let paints = 0;
  on('prompt.paint', () => {
    paints++;
    throw new Error('no box');
  });
  expect((await edit($, ctrlW('修改分词规则'))).text).toBe('修改分词');
  expect(paints).toBe(1);
});
