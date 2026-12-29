import { expect, test } from "./fixtures.js";

const open = async (page, id) => {
  await page.goto(`/p/direction/${id}`);
  await expect(page.locator("#verdict")).toContainText("Ошибок нет");
};
const entry = (page, name) => page.locator("details.entry").filter({ has: page.locator("summary strong", { hasText: name }) });

test("an edit waits for saving", async ({ page, factory }) => {
  const id = factory.project("Edit");
  await open(page, id);
  await page.getByLabel("Стиль").fill("ink drawing");
  await page.getByLabel("Стиль").blur();
  await expect(page.locator("#dirty")).toBeVisible();
  await page.reload();
  await expect(page.getByLabel("Стиль")).toHaveValue("ink drawing");
  expect(factory.read(id).style).not.toBe("ink drawing");
  await page.getByRole("button", { name: "Сохранить" }).click();
  await expect(page.locator("#toast")).toHaveText("Сохранено и проверено");
  await expect(page.locator("#dirty")).toBeHidden();
  expect(factory.read(id).style).toBe("ink drawing");
  await page.reload();
  await page.getByRole("button", { name: "Прошлая версия" }).click();
  await expect(page.getByLabel("Стиль")).not.toHaveValue("ink drawing");
});

test("a broken direction is explained and never saved", async ({ page, factory }) => {
  const id = factory.project("Wrong");
  await open(page, id);
  await entry(page, "pour").locator("summary").first().click();
  await entry(page, "pour").getByLabel("Что происходит").first().fill("");
  await entry(page, "pour").getByLabel("Что происходит").first().blur();
  await expect(page.locator("#verdict")).toContainText("Фабрика не примет этот файл");
  await page.getByRole("button", { name: "Сохранить" }).click();
  await expect(page.locator("#toast")).toHaveClass(/bad/);
  await expect(page.locator("#dirty")).toBeVisible();
  expect(factory.read(id).shots[0].beats[0].do).toBeTruthy();
  page.once("dialog", (dialog) => dialog.accept());
  await page.getByRole("button", { name: "Отменить правки" }).click();
  await expect(page.locator("#verdict")).toContainText("Ошибок нет");
});

test("a renamed hero keeps the parts", async ({ page, factory }) => {
  const id = factory.project("Rename");
  await open(page, id);
  await entry(page, "barista").locator("summary").click();
  await entry(page, "barista").getByLabel("Имя в файле").fill("Анна");
  await entry(page, "barista").getByLabel("Имя в файле").blur();
  await expect(page.locator("#toast")).toContainText("только латинские");
  await expect(entry(page, "barista").getByLabel("Имя в файле")).toHaveValue("barista");
  await entry(page, "barista").getByLabel("Имя в файле").fill("anna-1");
  await entry(page, "barista").getByLabel("Имя в файле").blur();
  await expect(entry(page, "anna-1")).toBeVisible();
  await entry(page, "anna-1").locator("summary").click();
  await entry(page, "anna-1").locator('[data-path$="/voice"]').fill("loud voice");
  await entry(page, "anna-1").locator('[data-path$="/voice"]').blur();
  await expect(page.locator("#verdict")).toContainText("Ошибок нет");
  await page.getByRole("button", { name: "Сохранить" }).click();
  await expect(page.locator("#toast")).toHaveText("Сохранено и проверено");
  const doc = factory.read(id);
  expect(doc.cast["anna-1"].voice).toBe("loud voice");
  expect(doc.shots[0].cast).toEqual(["anna-1"]);
});

test("shots, beats and checks are added and moved", async ({ page, factory }) => {
  const id = factory.project("Build");
  await open(page, id);
  await page.getByRole("button", { name: "+ Шот", exact: true }).click();
  const shot = entry(page, "shot3");
  await shot.locator("summary").first().click();
  await shot.getByRole("button", { name: "+ Действие" }).click();
  await shot.getByLabel("Что происходит").nth(1).fill("The rain stops");
  await shot.getByLabel("Что происходит").nth(1).blur();
  const checks = shot.locator(".sub").filter({ hasText: "Проверка готового видео" });
  await checks.getByRole("button", { name: "+ Вопрос" }).click();
  await checks.getByLabel("Ответ").fill("нет");
  await checks.getByLabel("Когда").fill("весь шот");
  await checks.getByLabel("Когда").blur();
  await shot.getByRole("button", { name: "Выше: шот shot3" }).click();
  await expect(page.locator(".shot summary strong").nth(1)).toHaveText("2. shot3");
  await expect(page.locator("#verdict")).toContainText("Шотов: 3");
  await page.getByRole("button", { name: "Сохранить" }).click();
  await expect(page.locator("#toast")).toHaveText("Сохранено и проверено");
  const made = factory.read(id).shots[1];
  expect(made.beats[1].do).toBe("The rain stops");
  expect(made.check).toEqual([{ ask: "Is the picture correct?", is: false, at: "all" }]);
});

test("a wrong answer stays in the field", async ({ page, factory }) => {
  await open(page, factory.project("Answer"));
  await entry(page, "pour").locator("summary").first().click();
  const answer = entry(page, "pour").getByLabel("Ответ").first();
  await answer.fill("может быть");
  await answer.blur();
  await expect(page.locator("#toast")).toContainText("Ответ: да, нет");
  await expect(answer).toHaveAttribute("aria-invalid", "true");
  await expect(page.locator("#dirty")).toBeHidden();
});

test("the file can be edited whole", async ({ page, factory }) => {
  const id = factory.project("Raw");
  await open(page, id);
  await page.getByRole("button", { name: "Файл целиком" }).click();
  const text = page.getByLabel("JSON режиссуры");
  await text.fill("{");
  await page.getByRole("button", { name: "Применить" }).click();
  await expect(page.locator("#toast")).toContainText("Ошибка в JSON");
  await text.fill(JSON.stringify({ ...factory.read(id), title: "Raw two" }));
  await page.getByRole("button", { name: "Применить" }).click();
  await expect(page.getByRole("heading", { name: "Raw two" })).toBeVisible();
});
