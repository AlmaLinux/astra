import { describe, expect, it } from "vitest";

import { htmlToPlainText } from "../htmlToPlainText";

// The same cases as core/tests/test_email_template_text_from_html.py: the two converters must agree.
describe("htmlToPlainText", () => {
  it("preserves Django template tags and drops images", () => {
    const text = htmlToPlainText(
      "<p>{% if oldest_wait_time %} The oldest request has been waiting for "
      + "<strong>{{ oldest_wait_time }} days</strong>.{% endif %}</p>"
      + "<p><img src='https://example.com/x.png' alt='X'>Should keep this.</p>",
    );

    expect(text).toContain("{% if oldest_wait_time %}");
    expect(text).toContain("{% endif %}");
    expect(text).toContain("**{{ oldest_wait_time }} days**");
    expect(text).toContain("Should keep this.");
    expect(text).not.toContain("example.com/x.png");
  });

  it("drops layout inheritance tags", () => {
    expect(htmlToPlainText('{% extends "email-layout" %}{% block content %}<p>Hi {{ name }}</p>{%- endblock -%}')).toBe(
      "Hi {{ name }}",
    );
  });

  it("turns the standard signature into a plain-text signature", () => {
    expect(htmlToPlainText("<p><em>The AlmaLinux Team</em></p>")).toBe("-- The AlmaLinux Team");
  });

  it("keeps the space between adjacent inline formatting", () => {
    expect(htmlToPlainText("<p>election: <strong>X</strong> <em>Y</em> <u>Z</u></p>")).toBe("election: **X** *Y* _Z_");
  });

  it("renders links in markdown style", () => {
    expect(htmlToPlainText("<p>See <a href='https://example.com'>Example</a>.</p>")).toBe(
      "See [Example](https://example.com).",
    );
  });

  it("renders headings, rules, quotes and lists", () => {
    const text = htmlToPlainText(
      "<h3>Title</h3><p>Para</p><hr><blockquote><p>Quoted</p></blockquote><ul><li>One</li><li>Two</li></ul>",
    );

    expect(text).toContain("### Title");
    expect(text).toContain("---");
    expect(text).toContain("> Quoted");
    expect(text).toContain("- One\n- Two");
  });

  it("keeps preformatted text as written", () => {
    expect(htmlToPlainText("<pre>line1\n  line2\n</pre>")).toBe("line1\n  line2");
  });
});
