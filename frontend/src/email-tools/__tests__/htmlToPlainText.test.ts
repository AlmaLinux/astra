import { describe, expect, it } from "vitest";

import { htmlToPlainText } from "../htmlToPlainText";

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

  it.each([
    ["drops HTML comments, between blocks and inside them", "<!-- a --><p>Hi<!-- b --> there</p>", "Hi there"],
    ["breaks a line at <br>, in a paragraph and between blocks", "<div><p>One</p><br><span>Two<br>Three</span></div>", "One Two Three"],
    ["keeps a link without an address as its text", "<p><a>Here</a> and <a href=' '>there</a></p>", "Here and there"],
    ["does not repeat an address that is its own text", "<p><a href='https://e.org'>https://e.org</a></p>", "https://e.org"],
    ["shows the address of a link with no text", "<p><a href='https://e.org'><img src='x.png'></a></p>", "https://e.org"],
    ["reads <b> and <i> like <strong> and <em>", "<p><b>Bold</b> <i>italic</i></p>", "**Bold** *italic*"],
    ["puts no markers round nothing", "<p>a<strong></strong><em></em><u></u>b</p>", "ab"],
    ["leaves no blank entries for empty blocks", "<p> </p><blockquote> </blockquote><ul><li> </li></ul><pre> </pre><p>Text</p>", "Text"],
    ["keeps text and inline elements that sit outside any paragraph", "Dear <strong>Ada</strong>", "Dear **Ada**"],
    ["keeps a blank line inside a quote unprefixed", "<blockquote><p>One</p><p>Two</p></blockquote>", "> One\n\n> Two"],
  ])("%s", (_rule, html, text) => {
    expect(htmlToPlainText(html)).toBe(text);
  });

  it("keeps preformatted text as written", () => {
    expect(htmlToPlainText("<pre>line1\n  line2\n</pre>")).toBe("line1\n  line2");
  });
});
