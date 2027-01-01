// Live chat between two people in two browsers: what one does reaches the other over the WebSocket,
// without a reload.
const { test, expect, apiLogin } = require('../support/session');

// the longest conversation of the seed; no other spec reads it
const STUDENT = { email: 'jonas.berg@example.com', name: 'Jonas Berg' };
const TEACHER = { email: 'sofia.martinez@example.com', name: 'Sofia Martinez' };

/** Open the conversation with somebody; answers the part of the page that shows it. */
async function openConversation(page, name) {
  await page.getByRole('region', { name: 'Conversations' }).getByText(name).first().click();
  const conversation = page.getByRole('region', { name: 'Conversation', exact: true });
  await expect(conversation.getByRole('heading', { name })).toBeVisible();
  return conversation;
}

test('typing and messages appear in the other browser at once', async ({ page, signIn, browser, baseURL }) => {
  await signIn(STUDENT.email, '/student/messages');
  const student = await openConversation(page, TEACHER.name);

  const other = await browser.newContext({ baseURL });
  await apiLogin(other.request, TEACHER.email);
  await other.addInitScript(() => window.localStorage.setItem('session_hint', String(Date.now())));
  const teacherPage = await other.newPage();
  await teacherPage.goto('/instructor/messages');
  const teacher = await openConversation(teacherPage, STUDENT.name);

  // the typing indicator exists on the socket only: no request could have brought it
  const draft = teacher.getByRole('textbox', { name: 'Message' });
  await expect(async () => {
    await draft.pressSequentially('.');
    await expect(student.getByLabel('Typing')).toBeVisible({ timeout: 1500 });
  }).toPass();

  await draft.fill('The book has a chapter on bootstrapping too.');
  await draft.press('Enter');
  await expect(student).toContainText('The book has a chapter on bootstrapping too.');

  await student.getByRole('textbox', { name: 'Message' }).fill('Then I will read that one first.');
  await student.getByRole('button', { name: 'Send' }).click();
  await expect(teacher).toContainText('Then I will read that one first.');

  await other.close();
});
