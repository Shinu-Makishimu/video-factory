import { spawn } from "node:child_process";
import { join } from "node:path";
import { expect, python, repo, test } from "./fixtures.js";

test("the storyboard shows what failed", async ({ page, factory }) => {
  await page.goto(`/p/board/${factory.project("Board")}`);
  await expect(page.getByText("Кадров пока нет")).toBeVisible();
  await page.getByRole("button", { name: "Нарисовать раскадровку" }).click();
  await expect(page.locator(".job .badge")).toHaveText("Готово");
  await expect(page.locator(".board > li")).toHaveCount(3);
  await expect(page.getByText("Не прошли проверку: 1")).toBeVisible();
  await expect(page.locator(".weak .miss")).toContainText("Is the cup empty? — нет, нужно да");
  await page.getByRole("button", { name: "Увеличить pour.start" }).click();
  await expect(page.locator("#zoom img")).toBeVisible();
  await page.getByRole("button", { name: "Закрыть" }).click();
  await expect(page.locator("#zoom")).toBeHidden();
});

test("a film is shot and played", async ({ page, factory }) => {
  await page.goto(`/p/shoot/${factory.project("Film")}`);
  await expect(page.locator(".takes .badge")).toHaveText(["Не снят", "Не снят"]);
  await page.getByRole("button", { name: "Снять фильм" }).click();
  await expect(page.locator(".takes .badge")).toHaveText(["Снят", "Посмотрите"]);
  await expect(page.locator(".takes .miss")).toContainText("Is she alone? — нет, нужно да (2.5 с)");
  await expect(page.locator(".film .facts")).toContainText("line");
  const film = page.getByLabel("Готовый фильм");
  const part = await page.request.get(await film.getAttribute("src"), { headers: { Range: "bytes=0-9" } });
  expect(part.status()).toBe(206);
  expect((await part.body()).length).toBe(10);
  await page.goto("/films");
  await expect(page.locator(".films li").filter({ hasText: "Film" })).toHaveCount(1);
});

test("a failed run says why", async ({ page, factory }) => {
  await page.goto(`/p/shoot/${factory.project("Broken")}`);
  await page.getByRole("button", { name: "Снять фильм" }).click();
  await expect(page.locator(".job [role=alert]")).toHaveText("Видеокарте не хватило памяти");
  await page.locator(".job summary").click();
  await expect(page.locator(".log")).toContainText("Шот pour");
});

test("jobs wait for each other and stop", async ({ page, factory }) => {
  const [slow, next] = [factory.project("Slow"), factory.project("Next")];
  await page.goto(`/p/shoot/${slow}`);
  await page.getByRole("button", { name: "Снять фильм" }).click();
  await expect(page.locator(".job .badge")).toHaveText("Идёт");
  await page.getByRole("button", { name: "Снять фильм" }).click();
  await expect(page.locator("#toast")).toContainText("уже есть задание");
  await page.goto(`/p/board/${next}`);
  await page.getByRole("button", { name: "Нарисовать раскадровку" }).click();
  await expect(page.locator(".job .badge")).toHaveText("В очереди");
  await page.goto("/queue");
  await expect(page.locator(".status")).toContainText("Съёмка: Slow +1");
  await page.locator("article", { hasText: "Slow" }).getByRole("button", { name: "Остановить" }).click();
  await expect(page.locator("article", { hasText: "Slow" }).locator(".badge")).toHaveText("Остановлено");
  await expect(page.locator("article", { hasText: "Next" }).locator(".badge")).toHaveText("Готово");
});

test("the queue waits for a render started elsewhere", async ({ page, factory }) => {
  const hold = "import sys, pathlib; from video_factory.storage import exclusive\nwith exclusive(pathlib.Path(sys.argv[1])): print('held', flush=True); sys.stdin.read()";
  const lock = join(factory.root, "runs/factory.lock");
  const other = spawn(python, ["-c", hold, lock], { env: { ...process.env, PYTHONPATH: join(repo, "src") } });
  await new Promise((ready) => other.stdout.once("data", ready));
  await page.goto(`/p/board/${factory.project("Patient")}`);
  await page.getByRole("button", { name: "Нарисовать раскадровку" }).click();
  await expect(page.locator(".job .badge")).toHaveText("В очереди");
  await page.goto("/queue");
  await expect(page.getByText("запущенная вне этого окна")).toBeVisible();
  other.stdin.end();
  await expect(page.locator("article", { hasText: "Patient" }).locator(".badge")).toHaveText("Готово");
});

test("a mistake is found before the queue", async ({ page, factory }) => {
  await page.goto(`/p/shoot/${factory.project("Bad", (doc) => { doc.shots[0].setup = "nowhere"; })}`);
  await expect(page.getByRole("alert")).toContainText("nowhere");
  await page.getByRole("button", { name: "Снять фильм" }).click();
  await expect(page.locator("#toast")).toHaveClass(/bad/);
  await expect(page.locator(".job")).toHaveCount(0);
});

test("settings are kept and the factory is examined", async ({ page }) => {
  await page.goto("/settings");
  await Promise.all([page.waitForResponse(/api\/settings/), page.getByLabel("Модель сценариста").selectOption("small-writer")]);
  await page.getByLabel("Куда класть готовые фильмы").fill("films");
  await page.getByLabel("Куда класть готовые фильмы").blur();
  await expect(page.locator("#toast")).toHaveText("Укажите полный путь к папке");
  await page.getByRole("button", { name: "Проверить" }).click();
  await expect(page.locator("#doctor")).toContainText("Test GPU");
  await page.reload();
  await expect(page.getByLabel("Модель сценариста")).toHaveValue("small-writer");
  await page.getByLabel("Модель сценариста").selectOption("");
});

test("pages fit a phone", async ({ page, factory }) => {
  const id = factory.project("Phone");
  await page.setViewportSize({ width: 375, height: 800 });
  for (const path of ["/", "/films", "/queue", "/settings", `/p/plot/${id}`, `/p/direction/${id}`, `/p/board/${id}`, `/p/shoot/${id}`]) {
    await page.goto(path);
    for (const details of await page.locator("details.entry").all()) await details.evaluate((d) => (d.open = true));
    expect(await page.evaluate(() => document.documentElement.scrollWidth), path).toBeLessThanOrEqual(375);
  }
});
