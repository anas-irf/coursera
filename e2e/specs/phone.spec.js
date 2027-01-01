// A phone: no page may be wider than the screen (docs/DESIGN.md). One table or one long name that
// stretches a column is enough to break that, and only a real layout shows it.
const { test, expect } = require('../support/session');

// a small Android phone, narrower than most
test.use({ viewport: { width: 360, height: 800 } });

const PAGES = {
  student: ['', '/my-learning', '/explore', '/grades', '/certificates', '/achievements', '/checkout', '/messages',
    '/notifications', '/account'],
  instructor: ['', '/courses', '/assignments', '/students', '/analytics', '/earnings', '/messages', '/notifications',
    '/account'],
  admin: ['', '/courses', '/courses/approvals', '/users', '/revenue', '/reports', '/settings', '/messages',
    '/notifications', '/account'],
};

for (const [role, pages] of Object.entries(PAGES)) {
  test(`no page of the ${role} is wider than a phone`, async ({ page, signIn }) => {
    await signIn(`demo.${role}@example.com`, `/${role}`);

    const tooWide = [];
    for (const path of pages.map((name) => `/${role}${name}`)) {
      await page.goto(path);
      await expect(page.locator('main h1')).toBeVisible();
      await expect(page.getByRole('status', { name: /^Loading/ })).toHaveCount(0);
      const extra = await page.evaluate(() => {
        const { scrollWidth, clientWidth } = document.documentElement;
        return scrollWidth - clientWidth;
      });
      if (extra > 0) tooWide.push(`${path} by ${extra} px`);
    }
    expect(tooWide).toEqual([]);
  });
}
