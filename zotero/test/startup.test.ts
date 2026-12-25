import { assert } from "chai";
import { config } from "../package.json";

describe("startup", function () {
  const getInstance = () =>
    (Zotero as unknown as Record<string, typeof addon | undefined>)[
      config.addonInstance
    ];

  it("should have plugin instance defined", function () {
    assert.isNotEmpty(getInstance());
  });

  it("should be initialized", function () {
    assert.isTrue(getInstance()?.data.initialized);
  });
});
