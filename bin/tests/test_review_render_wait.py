import unittest
from unittest.mock import Mock,patch
from PIL import Image
from review_capture import wait_review_render,stable_capture,collect_review


class RenderWaitTests(unittest.TestCase):
    def test_render_wait_is_half_a_second_and_cancellable(self):
        with patch('review_capture.time.sleep') as sleep:
            self.assertTrue(wait_review_render(lambda:False))
        self.assertAlmostEqual(sum(c.args[0] for c in sleep.call_args_list),.5)
        with patch('review_capture.time.sleep') as sleep:
            self.assertFalse(wait_review_render(lambda:True))
        sleep.assert_not_called()

    def test_loading_gap_resets_stability_and_no_loading_frame_is_captured(self):
        clock=[0.0];sample_times=[];browser=Mock()
        def screenshot(_roi):sample_times.append(clock[0]);return Image.new('RGB',(100,80),'black')
        browser.cropped.side_effect=screenshot
        ready=lambda:not .4<=clock[0]<1.2
        with patch('review_capture.time.monotonic',side_effect=lambda:clock[0]),\
             patch('review_capture.time.sleep',side_effect=lambda seconds:clock.__setitem__(0,clock[0]+seconds)):
            image=stable_capture(browser,None,Image.new('RGB',(100,80),'white'),ready=ready)
        self.assertIsNotNone(image)
        self.assertTrue(all(not .4<=t<1.2 for t in sample_times))
        self.assertGreaterEqual(clock[0],1.8)

    def test_delayed_selected_state_is_requeried_after_render_wait(self):
        clock=[0.0];browser=Mock();browser.driver.current_url='https://yuejuan.xkw.com/exam/marking/task/review/123'
        image=Image.new('RGB',(100,80));browser.cropped.return_value=image
        rows=[{'serial':1,'question':'二.8','score':'3','row':object()}]
        def script(code,*args):
            if 'currentPage' in code:return 1
            if 'btn.click()' in code:return False
            if 'other_selected:' in code:return {'live':True,'selected':clock[0]>=.6,'loading':False,'other_selected':False}
            return True
        browser.driver.execute_script.side_effect=script
        def capture(_b,_roi,before,**kw):return image if before is None else None
        with patch('review_capture.parse_review_rows',return_value=rows),\
             patch('review_capture.stable_capture',side_effect=capture),\
             patch('review_capture.time.sleep',side_effect=lambda seconds:clock.__setitem__(0,clock[0]+seconds)):
            result=collect_review(browser,[0,0,1,1],'8',lambda *a:None,max_pages=1)
        self.assertEqual(result['captured'],1)
        self.assertEqual(result['skipped'],0)
        self.assertGreaterEqual(clock[0],.5)


if __name__=='__main__':unittest.main()
