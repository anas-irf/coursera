// The login form, the demo sign-in, the role areas and what happens to visitors who are not allowed in.
const { test, expect, PASSWORD, API_URL } = require('../support/session');

const ACCOUNTS = [
  { email: 'demo.student@example.com', area: /\/student$/, label: 'student' },
  { email: 'james.okafor@example.com', area: /\/instructor$/, label: 'instructor' },
  { email: 'demo.admin@example.com', area: /\/admin$/, label: 'admin' },
];

async function submitLogin(page, email, password) {
  await page.goto('/login');
  await page.locator('input[name="email"]').fill(email);
  await page.locator('input[name="password"]').fill(password);
  await page.getByRole('button', { name: 'Log in', exact: true }).click();
}

for (const account of ACCOUNTS) {
  test(`a ${account.label} signs in with the form and lands in their own area`, async ({ page }) => {
    await submitLogin(page, account.email, PASSWORD);

    await expect(page).toHaveURL(account.area);
  });
}

test('a wrong password is refused and the visitor stays on the login page', async ({ page }) => {
  await submitLogin(page, 'demo.student@example.com', 'definitely-not-the-password');

  await expect(page.getByRole('alert')).toContainText('Invalid credentials');
  await expect(page).toHaveURL(/\/login/);
});

test('the form asks for a valid e-mail address and a password', async ({ page }) => {
  await submitLogin(page, 'not-an-address', '');

  await expect(page.getByText('Please enter a valid email')).toBeVisible();
  await expect(page.getByText('Password is required')).toBeVisible();
  await expect(page).toHaveURL(/\/login/);
});

test('the demo opens every role in one click, without a password', async ({ page }) => {
  for (const [role, area] of [['Student', /\/student$/], ['Instructor', /\/instructor$/], ['Admin', /\/admin$/]]) {
    await page.context().clearCookies();
    await page.goto('/login');
    await page.getByRole('button', { name: `Explore as ${role}` }).click();
    await expect(page).toHaveURL(area);
  }
});

test('a visitor of the demo gets a student of their own, who can go to the checkout', async ({ page }) => {
  await page.goto('/login');
  await page.getByRole('button', { name: 'Explore as New student' }).click();
  await expect(page).toHaveURL(/\/student$/);

  // the demo student is a Plus member and sees no checkout; this one has not bought anything
  await page.goto('/student/checkout');
  await expect(page.locator('main')).toContainText('4242 4242 4242 4242');
  await expect(page.getByRole('button', { name: 'Continue to secure checkout' })).toBeEnabled();
  await expect(page.getByRole('button', { name: 'Switch demo role' })).toContainText('Demo: New student');
});

test('a demo account switches to another role from the top bar', async ({ page, signIn }) => {
  await signIn('demo.student@example.com', '/student');
  await expect(page.locator('main')).toContainText('Welcome back');

  await page.getByRole('button', { name: 'Switch demo role' }).click();
  await page.getByRole('menuitemradio', { name: /Instructor/ }).click();

  await expect(page).toHaveURL(/\/instructor$/);
  await expect(page.locator('main')).toContainText('Recent Enrollments');
});

test('a visitor without a session is sent to the login page', async ({ page }) => {
  await page.goto('/student/grades');

  await expect(page).toHaveURL(/\/login/);
});

test('a role cannot open the area of another role', async ({ page, signIn }) => {
  await signIn('demo.student@example.com', '/admin/users');
  await expect(page).toHaveURL(/\/student$/);

  await page.goto('/instructor/earnings');
  await expect(page).toHaveURL(/\/student$/);
});

test('a deactivated account cannot sign in', async ({ page }) => {
  await submitLogin(page, 'grace.mwangi@example.com', PASSWORD);

  await expect(page).toHaveURL(/\/login/);
});

test('the session is kept out of reach of scripts', async ({ page }) => {
  await submitLogin(page, 'demo.student@example.com', PASSWORD);
  await expect(page).toHaveURL(/\/student$/);

  // whatever a script on the page could read: storage and the cookies it can see
  const readable = await page.evaluate(() => ({
    storage: JSON.stringify(Object.fromEntries(Object.entries(window.localStorage))),
    cookies: document.cookie,
  }));
  expect(readable.storage).not.toMatch(/access_token|refresh_token|eyJ/);
  expect(readable.cookies).not.toContain('coursera_access');
  expect(readable.cookies).not.toContain('coursera_refresh');

  // yet the session is there: the browser context holds both HttpOnly cookies
  const names = (await page.context().cookies()).map((cookie) => cookie.name);
  expect(names).toEqual(expect.arrayContaining(['coursera_access', 'coursera_refresh']));
});

test('a signed in user stays signed in after a reload', async ({ page, signIn }) => {
  await signIn('demo.student@example.com', '/student');

  await page.reload();

  await expect(page).toHaveURL(/\/student$/);
  await expect(page.locator('body')).toContainText('Welcome back');
});

test('after the server ended the session the next visit is sent to the login page', async ({ page, signIn }) => {
  await signIn('demo.student@example.com', '/student');
  const logout = await page.context().request.post(`${API_URL}/auth/logout/`, {
    headers: { 'X-Requested-With': 'XMLHttpRequest', Origin: new URL(page.url()).origin },
  });
  expect(logout.status()).toBe(205);

  await page.goto('/student/grades');

  await expect(page).toHaveURL(/\/login/);
});

test('the dark theme is chosen once and kept across visits', async ({ page }) => {
  await page.goto('/login');
  const html = page.locator('html');
  const dark = (await html.getAttribute('class') || '').includes('dark');

  await page.getByRole('button', { name: dark ? 'Switch to light theme' : 'Switch to dark theme' }).click();
  await page.reload();

  if (dark) await expect(html).not.toHaveClass(/dark/);
  else await expect(html).toHaveClass(/dark/);
});
