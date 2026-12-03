"""Deterministic calculators for synthetic adult examples."""

from typing import Annotated, Literal

from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

Systolic = Annotated[float, Field(strict=True, ge=30, le=300, title="Систолическое давление, мм рт. ст.")]
Diastolic = Annotated[float, Field(strict=True, ge=15, le=200, title="Диастолическое давление, мм рт. ст.")]
HeartRate = Annotated[float, Field(strict=True, ge=20, le=300, title="ЧСС, уд/мин")]
Eye = Literal[1, 2, 3, 4]
Verbal = Literal[1, 2, 3, 4, 5]
Motor = Literal[1, 2, 3, 4, 5, 6]

METHODS = {
    "bmi": ("Индекс массы тела · BMI", "Общая оценка",
            "https://www.cdc.gov/bmi/adult-calculator/bmi-categories.html"),
    "gcs": ("Шкала комы Глазго · GCS", "Реанимация",
            "https://www.glasgowcomascale.org/what-is-gcs/"),
    "egfr": ("Расчетная СКФ · CKD-EPI 2021", "Нефрология",
             "https://doi.org/10.1056/NEJMoa2102953"),
    "mean_arterial_pressure": ("Среднее артериальное давление · MAP", "Гемодинамика",
                               "https://www.ncbi.nlm.nih.gov/books/NBK538226/"),
    "shock_index": ("Шоковый индекс · Shock Index", "Гемодинамика",
                    "https://pubmed.ncbi.nlm.nih.gov/5633129/"),
}


def result(name, value, unit, components, interpretation, category=None, color=None):
    title, specialty, source = METHODS[name]
    return {
        "title": title, "specialty": specialty, "value": round(value, 2), "unit": unit,
        "components": components, "interpretation": interpretation,
        "category": category, "color": color, "source": source,
    }


def bmi(
    weight_kg: Annotated[float, Field(strict=True, ge=15, le=500, title="Масса тела, кг")],
    height_cm: Annotated[float, Field(strict=True, ge=70, le=260, title="Рост, см")],
) -> dict:
    """Рассчитывает ИМТ взрослого по массе в килограммах и росту в сантиметрах."""
    height_m = height_cm / 100
    value = weight_kg / height_m**2
    if value < 18.5:
        category, color = "Недостаточная масса", "amber"
    elif value < 25:
        category, color = "Здоровый диапазон ИМТ", "green"
    elif value < 30:
        category, color = "Избыточная масса", "amber"
    else:
        category, color = "Категория ожирения по ИМТ", "red"
    return result("bmi", value, "кг/м²", {
        "Масса, кг": weight_kg, "Рост, м": height_m, "Формула": "масса / рост²",
    }, "ИМТ — скрининговый показатель. Интерпретируют вместе с другими данными.", category, color)


def gcs(
    eye: Annotated[Eye, Field(title="E · открывание глаз", description="1 — нет, 2 — на давление, 3 — на звук, 4 — спонтанно")],
    verbal: Annotated[Verbal, Field(title="V · речевая реакция", description="1 — нет, 2 — звуки, 3 — слова, 4 — спутанная речь, 5 — ориентирован")],
    motor: Annotated[Motor, Field(title="M · двигательная реакция", description="1 — нет, 2 — разгибание, 3 — патологическое сгибание, 4 — нормальное сгибание, 5 — локализация, 6 — выполнение команд")],
) -> dict:
    """Суммирует наблюдаемые компоненты E, V и M. При невозможности оценки компонента общий балл не рассчитывается."""
    return result("gcs", eye + verbal + motor, "баллов из 15", {
        "Открывание глаз (E)": eye, "Речь (V)": verbal, "Движения (M)": motor,
    }, "Показывайте все три компонента и учитывайте динамику оценки.")


def egfr(
    age_years: Annotated[int, Field(strict=True, ge=18, le=120, title="Возраст, лет")],
    sex: Annotated[Literal["female", "male"], Field(title="Коэффициент по полу")],
    creatinine: Annotated[float, Field(strict=True, gt=0, le=3000, title="Сывороточный креатинин")],
    creatinine_unit: Annotated[Literal["mg/dL", "umol/L"], Field(title="Единица креатинина")],
) -> dict:
    """Оценивает СКФ взрослого по креатинину, возрасту и полу. Единица креатинина обязательна."""
    scr = creatinine / 88.4 if creatinine_unit == "umol/L" else creatinine
    if not 0.1 <= scr <= 35:
        raise ToolError("Проверьте значение и единицу креатинина. Допустимый диапазон 0,1–35 мг/дл.")
    female = sex == "female"
    kappa, alpha = (0.7, -0.241) if female else (0.9, -0.302)
    ratio = scr / kappa
    value = 142 * min(ratio, 1)**alpha * max(ratio, 1)**-1.2 * 0.9938**age_years
    return result("egfr", value * (1.012 if female else 1), "мл/мин/1,73 м²", {
        "Возраст, лет": age_years, "Креатинин, мг/дл": round(scr, 3),
        "κ": kappa, "α": alpha,
    }, "Оценку интерпретируют с учетом динамики креатинина и других данных о функции почек.")


def mean_arterial_pressure(systolic: Systolic, diastolic: Diastolic) -> dict:
    """Оценивает среднее артериальное давление по двум измерениям в мм рт. ст."""
    if systolic <= diastolic:
        raise ToolError("Проверьте давление. Систолическое значение должно быть выше диастолического.")
    value = diastolic + (systolic - diastolic) / 3
    return result("mean_arterial_pressure", value, "мм рт. ст.", {
        "Систолическое": systolic, "Диастолическое": diastolic,
        "Пульсовое давление": systolic - diastolic, "Формула": "ДАД + (САД − ДАД) / 3",
    }, "Приближенная оценка за сердечный цикл. Интерпретация зависит от клинического контекста.")


def shock_index(heart_rate: HeartRate, systolic: Systolic) -> dict:
    """Рассчитывает отношение ЧСС в уд/мин к систолическому давлению в мм рт. ст."""
    return result("shock_index", heart_rate / systolic, "", {
        "ЧСС, уд/мин": heart_rate, "САД, мм рт. ст.": systolic, "Формула": "ЧСС / САД",
    }, "Показатель интерпретируют вместе с другими признаками и динамикой гемодинамики.")


STDIO_TOOLS = (bmi, gcs, egfr)
SSE_TOOLS = (*STDIO_TOOLS, mean_arterial_pressure, shock_index)
