use std::time::SystemTime;

use maud::{Markup, html};

use super::{link, page};
use crate::project::Card;

fn ago(time: SystemTime) -> String {
    let minutes = time.elapsed().map_or(0, |d| d.as_secs() / 60);
    match minutes {
        0 => "только что".into(),
        1..60 => format!("{minutes} мин назад"),
        60..1440 => format!("{} ч назад", minutes / 60),
        _ => format!("{} дн назад", minutes / 1440),
    }
}

pub fn render(cards: &[Card]) -> Markup {
    let body = html! {
        div.head { h1 { "Проекты" } }
        div.columns {
            form.panel data-form="/api/new" {
                h2 { "Новый фильм" }
                label.field { span { "Название" } input name="title" required placeholder="Последняя чашка"; }
                label.field { span { "О чём он" } textarea name="plot" rows="3" placeholder="Можно начать с пары фраз и дописать потом" {} }
                button.primary { "Создать" }
            }
            form.panel data-form="/api/copy" {
                h2 { "Из готового файла" }
                label.field { span { "Путь к файлу режиссуры" } input name="source" required placeholder="private/directions/film.json"; }
                p.muted { "Файл и его картинки скопируются в новый проект, исходник не изменится." }
                button { "Скопировать" }
            }
        }
        label.field.search { span { "Найти проект" } input #search type="search" data-filter=".cards li"; }
        @for group in ["Мои проекты", "Файлы режиссуры", "Пример"] {
            @let own: Vec<_> = cards.iter().filter(|c| c.group == group).collect();
            @if !own.is_empty() {
                h2 { (group) }
                ul.cards {
                    @for card in own {
                        li {
                            a href=(link(if card.shots > 0 { "direction" } else { "plot" }, &card.id)) {
                                strong { (card.title) }
                                span.muted { @if card.shots > 0 { "Шотов: " (card.shots) } @else { "Пока только сюжет" } " · " (ago(card.changed)) }
                                span.path { (card.id) }
                            }
                        }
                    }
                }
            }
        }
    };
    page("Проекты", "/", body)
}
