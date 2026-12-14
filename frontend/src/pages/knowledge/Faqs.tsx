import { Checkbox, Field, TextArea } from "../../components/Form";
import { ItemList } from "../../components/ItemList";
import type { Faq } from "../../services/api";

export function Faqs() {
  return (
    <ItemList<Faq>
      path="/faqs"
      noun="a question"
      intro="Answers your assistant may give in your name. A question that is off won’t be used."
      name={(faq) => faq.question}
      summary={(faq) => faq.answer || "Needs your answer"}
      fields={(faq) => (
        <>
          <Field label="Question" name="question" maxLength={300} defaultValue={faq?.question} />
          <TextArea label="Answer" name="answer" defaultValue={faq?.answer} />
          {/* Opening a suggested question to answer it is taken as wanting it on. */}
          <Checkbox label="The assistant can use this" name="active" defaultChecked={faq ? faq.active || !faq.answer : true} />
        </>
      )}
      read={(form) => ({
        question: String(form.get("question")),
        answer: String(form.get("answer")),
        active: form.has("active"),
      })}
    />
  );
}
