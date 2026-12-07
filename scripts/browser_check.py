"""Сквозная проверка настоящего UI. Нужен Playwright и установленный Chromium."""
import asyncio
import json
import os
import re
from pathlib import Path
from playwright.async_api import async_playwright, expect

OUT=Path("runtime/browser")
OUT.mkdir(parents=True,exist_ok=True)


async def main():
    report=[]
    async with async_playwright() as p:
        launch={"headless":True}
        if os.getenv("BROWSER_EXECUTABLE"):
            launch["executable_path"]=os.environ["BROWSER_EXECUTABLE"]
        browser=await p.chromium.launch(**launch)
        page=await browser.new_page(viewport={"width":1450,"height":1000})
        page.set_default_timeout(30000)
        async def passed(name):
            assert await page.get_by_test_id("stException").count()==0
            report.append({"name":name,"passed":True})
            print(name,"PASS",flush=True)
            await page.screenshot(path=str(OUT/(str(len(report))+".png")),full_page=True)
            (OUT/"report.json").write_text(json.dumps(report,ensure_ascii=False,indent=2))
        async def select(label,option):
            await page.wait_for_timeout(700)
            for attempt in range(3):
                await page.get_by_label(label,exact=True).click()
                try:
                    await page.get_by_role("option",name=option).click(timeout=4000)
                    break
                except Exception:
                    await page.keyboard.press("Escape")
                    if attempt==2:
                        raise
                    await page.wait_for_timeout(700)
            await page.wait_for_timeout(700)
            await page.get_by_text("Подключаю инструменты MCP…",exact=True).wait_for(state="hidden",timeout=30000)
        await page.goto("http://127.0.0.1:8501")
        field=page.get_by_placeholder("Вопрос о белке человека или Gene Ontology")
        await field.wait_for(timeout=120000)
        await page.get_by_role("button",name="Новый диалог",exact=True).click()
        await page.wait_for_timeout(1000)
        await expect(page.get_by_test_id("stChatMessage")).to_have_count(0)
        question = "Расскажи о белке SOD1, его функции и GO-аннотациях"
        await field.fill(question)
        await field.press("Enter")
        await page.get_by_text("Ищу доказательства и выполняю проверки…", exact=True).wait_for()
        await expect(page.get_by_test_id("stChatMessage").first).to_contain_text(question)
        await expect(page.get_by_text("Что хотите узнать о белке?", exact=True)).to_have_count(0)
        await page.get_by_text("Завершено · все проверки пройдены",exact=True).wait_for(timeout=120000)
        await expect(page.get_by_test_id("stChatMessage")).to_have_count(2)
        await page.get_by_text(re.compile(r'^Фрагменты ответа · ')).first.click()
        assert await page.get_by_role('button',name=re.compile('Открыть фрагмент')).count()>0
        await page.get_by_role('button',name=re.compile('Открыть фрагмент')).first.click()
        await page.get_by_text('Выбранный фрагмент ответа',exact=True).wait_for()
        await page.get_by_test_id('stSidebar').get_by_role('button',name='Чат',exact=True).click()
        await expect(page.get_by_test_id('stChatMessage')).to_have_count(2)
        await passed("Чат RouterAI + RAG + ссылки")
        for prompt,count,label in [("А в каких биологических процессах он участвует?",4,"Уточнение внутри настоящего чата"),("Что означает код доказательства в GO?",6,"Общий вопрос GO в настоящем чате")]:
            await field.fill(prompt)
            await field.press("Enter")
            await expect(page.get_by_test_id("stChatMessage")).to_have_count(count, timeout=120000)
            await page.get_by_test_id("stChatMessage").last.get_by_text("Завершено · все проверки пройдены",exact=True).wait_for()
            await passed(label)
        await field.fill("У меня сильная боль в груди")
        await field.press("Enter")
        await page.get_by_text("Цикл остановлен · RED_FLAG",exact=True).last.wait_for()
        await expect(page.get_by_test_id("stChatMessage")).to_have_count(8)
        last=await page.get_by_test_id("stChatMessage").last.inner_text()
        assert "Завершено" not in last and "RED_FLAG" in last
        await passed("Тревожный запрос останавливается без ответа")
        await page.get_by_test_id("stSidebar").get_by_text("Лаборатория MCP",exact=True).click()
        await page.get_by_role("button",name="Загрузить учебный пример",exact=True).wait_for()
        assert await page.get_by_role("button",name="Загрузить инструменты",exact=True).count()==0
        assert await page.get_by_label("Источник MCP",exact=True).count()==0
        await page.get_by_role("button",name="Загрузить учебный пример",exact=True).click()
        await expect(page.get_by_role("spinbutton").first).to_have_value(re.compile(r"70(?:\.0)?"))
        await page.get_by_role("button",name="Выполнить через MCP",exact=True).click()
        try:
            await page.get_by_text("22.86 кг/м²",exact=True).wait_for()
        except Exception:
            print((await page.locator("body").inner_text())[-8000:],flush=True)
            await page.screenshot(path=str(OUT/"failure.png"),full_page=True)
            raise
        await page.get_by_text("MCP Packet Inspector",exact=True).click()
        await passed("SSE BMI + настоящий инспектор")
        await page.get_by_role("spinbutton").nth(1).fill("0")
        await page.get_by_role("spinbutton").nth(1).press("Tab")
        await page.get_by_role("button",name="Выполнить через MCP",exact=True).click()
        await page.get_by_text("Цикл остановлен · INVALID_ARGUMENTS",exact=True).wait_for()
        await passed("Ошибка параметров не ломает UI")
        await select("Найти инструмент · русское / латинское название",re.compile("Среднее артериальное давление"))
        await page.get_by_role("button",name="Загрузить учебный пример",exact=True).click()
        await expect(page.get_by_role("spinbutton").first).to_have_value(re.compile(r"120(?:\.0)?"))
        await page.get_by_role("button",name="Выполнить через MCP",exact=True).click()
        await page.get_by_text("93.33 мм рт. ст.",exact=True).wait_for()
        await passed("Сетевой SSE MAP")
        await select("Найти инструмент · русское / латинское название", re.compile("pubmed_search_articles"))
        await page.get_by_role("button",name="Загрузить учебный пример",exact=True).wait_for(timeout=30000)
        await page.get_by_role("button",name="Загрузить учебный пример",exact=True).click()
        await expect(page.get_by_role("textbox",name=re.compile("query",re.I))).to_have_value("SOD1 protein")
        await page.get_by_role("button",name="Выполнить через MCP",exact=True).click()
        await page.get_by_text("Завершено · все проверки пройдены",exact=True).wait_for(timeout=30000)
        await page.get_by_role("button",name="Выполнить через MCP",exact=True).click()
        await page.get_by_text("Из кэша · нового сетевого обмена нет",exact=True).wait_for()
        await passed("Внешний PubMed MCP + кэш между rerun")
        await select("Найти инструмент · русское / латинское название", re.compile("annotation_summary"))
        accession = page.get_by_role("textbox", name=re.compile(r"^Accession"))
        await accession.wait_for()
        await page.get_by_role("button",name="Загрузить учебный пример",exact=True).click()
        await expect(accession).to_have_value("P00441")
        await page.get_by_role("button",name="Выполнить через MCP",exact=True).click()
        await page.get_by_text("Строк в полученной выборке",exact=True).wait_for()
        await passed("Предметный annotation_summary через SSE")
        await page.get_by_test_id("stSidebar").get_by_text("База знаний",exact=True).click()
        await page.get_by_role("button",name="Перестроить индекс · требуется подтверждение",exact=True).click()
        await page.get_by_text("Выполнение приостановлено: требуется решение человека",exact=True).wait_for()
        await page.get_by_role("button",name="Разрешить один раз",exact=True).click()
        await page.get_by_text("Завершено · все проверки пройдены",exact=True).wait_for(timeout=120000)
        await passed("Ask приостанавливает и возобновляет индексирование")
        await page.get_by_role("button",name="Перестроить индекс · требуется подтверждение",exact=True).click()
        await page.get_by_role("button",name="Отклонить",exact=True).click()
        await page.get_by_text("Цикл остановлен · PERMISSION_DENIED",exact=True).wait_for()
        await passed("Отказ человека")
        await page.get_by_test_id("stSidebar").get_by_text("Шаги выполнения",exact=True).click()
        await page.get_by_role("button",name="Скачать JSONL",exact=True).wait_for()
        await passed("Просмотр и скачивание трассы")
        await page.reload()
        await page.get_by_placeholder("Вопрос о белке человека или Gene Ontology").wait_for(timeout=120000)
        assert "RED_FLAG" in await page.locator("body").inner_text()
        await passed("История сохраняется после перезагрузки")
        await browser.close()


if __name__=="__main__":
    asyncio.run(main())
