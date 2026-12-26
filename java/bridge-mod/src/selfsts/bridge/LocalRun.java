package selfsts.bridge;

import basemod.BaseMod;
import basemod.interfaces.PostUpdateSubscriber;
import com.badlogic.gdx.Gdx;
import com.evacipated.cardcrawl.modthespire.lib.SpireInitializer;
import com.evacipated.cardcrawl.modthespire.lib.SpirePatch;
import com.megacrit.cardcrawl.core.CardCrawlGame;
import com.megacrit.cardcrawl.core.CardCrawlGame.GameMode;
import com.megacrit.cardcrawl.ui.buttons.ReturnToMenuButton;
import com.megacrit.cardcrawl.ui.buttons.UnlockConfirmButton;
import java.io.File;

/** One local run. Let the game's own buttons grant unlocks and its dispose() flush pending saves. */
@SpireInitializer
public final class LocalRun implements PostUpdateSubscriber {
  private static final boolean enabled = Boolean.getBoolean("selfsts.local");
  private static final File finish = new File("local-finish");
  private static final File quit = new File("local-quit");
  private boolean playing;

  public static void initialize() {
    if (enabled) BaseMod.subscribe(new LocalRun());
  }

  @SpirePatch(clz = ReturnToMenuButton.class, method = "update")
  public static class Return {
    public static void Postfix(ReturnToMenuButton __instance) {
      if (enabled && __instance.show && finish.exists()) {
        __instance.hb.clicked = true;
      }
    }
  }

  @SpirePatch(clz = UnlockConfirmButton.class, method = "update")
  public static class Confirm {
    public static void Prefix(UnlockConfirmButton __instance) {
      if (enabled && finish.exists()) __instance.hb.clicked = true;
    }
  }

  @Override
  public void receivePostUpdate() {
    if (CardCrawlGame.mode == GameMode.GAMEPLAY) playing = true;
    if (playing && CardCrawlGame.mode == GameMode.CHAR_SELECT) {
      Gdx.files.local("local-menu").writeString("returned", false);
      Gdx.app.exit();
    } else if (quit.exists()) {
      Gdx.app.exit();
    }
  }

  @SpirePatch(clz = CardCrawlGame.class, method = "dispose")
  public static class Closed {
    public static void Postfix() {
      if (enabled) Gdx.files.local("local-closed").writeString("closed", false);
    }
  }
}
