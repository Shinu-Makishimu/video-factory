import { existsSync } from "node:fs";
import { join } from "node:path";
import { expect, test } from "./fixtures.js";

const png = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==", "base64");

async function create(page, title, plot = "") {
  await page.goto("/");
  await page.getByLabel("Название").fill(title);
  await page.getByLabel("О чём он").fill(plot);
  await page.getByRole("button", { name: "Создать" }).click();
  await expect(page.getByRole("heading", { name: title, level: 1 })).toBeVisible();
  return page.locator(".project").getAttribute("data-id");
}

test("a plot becomes a direction", async ({ page, factory }) => {
  const id = await create(page, "Кофе", "Бариста наливает кофе");
  await page.getByLabel("Формат").selectOption("9:16");
  await page.getByLabel("Длина, секунд").fill("30");
  await page.getByLabel("Длина, секунд").blur();
  await page.locator("#picture-file").setInputFiles({ name: "Анна.png", mimeType: "image/png", buffer: png });
  await expect(page.locator(".picture").getByLabel("Имя")).toHaveValue("Анна");
  await expect.poll(() => page.locator(".picture img").evaluate((i) => i.naturalWidth)).toBe(1);
  await page.locator(".picture").getByLabel("Что это").selectOption("prop");
  await page.getByRole("button", { name: "Написать режиссуру" }).click();
  await page.getByRole("link", { name: "Открыть и проверить" }).click();
  await expect(page.locator("#verdict")).toContainText("Ошибок нет");
  const doc = factory.read(id);
  expect(doc.format).toBe("9:16");
  expect(doc.style).toContain("--duration 30");
  expect(doc.style).toContain("--prop Анна=");
  await page.getByRole("button", { name: "История сценариста" }).click();
  await expect(page.locator("#story")).toHaveText("Замысел");
});

test("a rewritten plot can be taken back", async ({ page }) => {
  await create(page, "Черновик", "мой текст");
  await page.getByRole("button", { name: "Переписать как сценарист" }).click();
  await expect(page.locator("#plot")).toHaveValue("Переписано: мой текст");
  await page.getByRole("button", { name: "Вернуть мой текст" }).click();
  await expect(page.locator("#plot")).toHaveValue("мой текст");
});

test("the plot survives a reload and may come from a file", async ({ page }) => {
  await create(page, "Файл");
  const file = { name: "plot.txt", mimeType: "text/plain", buffer: Buffer.from("\uFEFFиз файла") };
  await Promise.all([page.waitForResponse(/api\/plot/), page.locator("#plot-file").setInputFiles(file)]);
  await page.reload();
  await expect(page.locator("#plot")).toHaveValue("из файла");
});

test("what is missing is said at once", async ({ page }) => {
  await create(page, "Пусто");
  await page.getByRole("button", { name: "Написать режиссуру" }).click();
  await expect(page.locator("#toast")).toHaveText("Напишите сюжет");
  await page.locator("#picture-file").setInputFiles({ name: "notes.pdf", mimeType: "application/pdf", buffer: png });
  await expect(page.locator("#toast")).toContainText("нужна картинка");
});

test("a direction is copied with its picture", async ({ page, factory }) => {
  const { writeFileSync } = await import("node:fs");
  writeFileSync(join(factory.root, "private/directions/face.png"), png);
  const source = factory.project("Original", (doc) => { doc.cast.barista.picture = "face.png"; });
  await page.goto("/");
  await page.getByLabel("Путь к файлу режиссуры").fill(join(factory.root, source));
  await page.getByRole("button", { name: "Скопировать" }).click();
  await expect(page.locator("#verdict")).toContainText("Ошибок нет");
  const id = await page.locator(".project").getAttribute("data-id");
  expect(id).not.toBe(source);
  expect(existsSync(join(factory.root, id, "../face.png"))).toBe(true);
});

test("projects are found by name", async ({ page, factory }) => {
  factory.project("Needle");
  await page.goto("/");
  await page.getByLabel("Найти проект").fill("needle");
  await expect(page.locator(".cards li:visible")).toHaveCount(1);
});
